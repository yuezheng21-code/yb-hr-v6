"""A logout ends the session of the device that logs out, on the server too (owner, 2026-11-19: only this device, not
the account everywhere); and file bytes can be kept in S3 / R2 instead of the database (off unless configured)."""
from __future__ import annotations

import io
import os
import unittest
from unittest.mock import patch

import bcrypt
from fastapi import HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

import backend.config as cfg
from backend.database import Base
from backend.middleware.auth import (MAX_ENDED_SESSIONS, SESSION_COOKIE_NAME, SESSION_MAX_AGE_SECONDS, _decode_token,
                                     create_access_token, end_session, ended_sessions, get_current_user,
                                     password_fingerprint, token_for)
from backend.models.user import User
from backend.routers.auth import logout, refresh_token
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

    # ── logout: this device's session ends on the server, the account's other sessions go on ──────────────────

    def me(self, token: str, bearer: bool = False):
        request = _make_request("/api/v1/auth/me", **({"bearer": token} if bearer else {"cookie": f"{SESSION_COOKIE_NAME}={token}"}))
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token) if bearer else None
        return get_current_user(request, credentials=credentials, db=self.db), request

    def refused(self, token: str) -> None:
        with self.assertRaises(HTTPException) as ended:
            self.me(token)
        self.assertEqual((ended.exception.status_code, ended.exception.detail), (401, "Session has been signed out"))

    def sign_out(self, token: str, cookie: bool = False) -> None:
        how = {"cookie": f"{SESSION_COOKIE_NAME}={token}"} if cookie else {"bearer": token}
        logout(_make_request("/api/v1/auth/logout", **how), Response(), db=self.db)

    def test_a_logout_ends_the_session_of_this_device_only(self):
        desk, tablet = token_for(self.user), token_for(self.user)      # one account on two devices, same second
        self.assertEqual(self.me(desk)[0].id, self.user.id)
        self.sign_out(desk, cookie=True)                               # the browser sends the cookie
        self.refused(desk)                                             # a copied token is worthless now
        self.assertEqual(self.me(tablet)[0].id, self.user.id)          # the site tablet keeps running
        self.assertEqual(self.me(tablet, bearer=True)[0].id, self.user.id)

    def test_logging_in_again_in_the_same_second_works(self):
        first = token_for(self.user, auth_time=1_900_000_000)
        self.sign_out(first)
        again = token_for(self.user, auth_time=1_900_000_000)
        self.refused(first)
        self.assertEqual(self.me(again)[0].id, self.user.id)

    def test_refreshing_or_switching_keeps_the_session_so_the_logout_ends_all_its_tokens(self):
        first = token_for(self.user)
        _, request = self.me(first)
        refreshed = refresh_token(request, Response(), self.user)["access_token"]
        self.assertEqual(_decode_token(refreshed)["sid"], _decode_token(first)["sid"])
        self.sign_out(refreshed)
        self.refused(first)
        self.refused(refreshed)

    def test_a_session_from_before_the_session_id_is_ended_by_its_login_second(self):
        def legacy(auth_time: int) -> str:                             # what a token looked like before
            return create_access_token({"sub": str(self.user.id), "role": "hr", "pv": password_fingerprint(self.user),
                                        "auth_time": auth_time})
        mine, other = legacy(1_900_000_000), legacy(1_900_000_050)
        _, request = self.me(mine)
        carried = refresh_token(request, Response(), self.user)["access_token"]   # keeps the old session's key
        self.sign_out(mine)
        self.refused(mine)
        self.refused(carried)
        self.assertEqual(self.me(other)[0].id, self.user.id)

    def test_ended_sessions_are_forgotten_once_none_of_their_tokens_can_be_valid_and_the_list_stays_small(self):
        lifetime = SESSION_MAX_AGE_SECONDS + cfg.ACCESS_TOKEN_EXPIRE_MINUTES * 60
        end_session(self.user, {"sid": "long-ago", "auth_time": 1_000}, now=2_000)
        self.assertEqual(ended_sessions(self.user), {"long-ago": 1_000 + lifetime})
        end_session(self.user, {"sid": "today", "auth_time": 5_000_000}, now=5_000_000)
        self.assertEqual(list(ended_sessions(self.user)), ["today"])
        for n in range(MAX_ENDED_SESSIONS + 25):
            end_session(self.user, {"sid": f"s{n}", "auth_time": 5_000_000 + n}, now=5_000_000)
        rows = ended_sessions(self.user)
        self.assertEqual(len(rows), MAX_ENDED_SESSIONS)
        self.assertIn(f"s{MAX_ENDED_SESSIONS + 24}", rows)             # the newest are the ones kept
        self.user.revoked_sessions = "not json"
        self.assertEqual(ended_sessions(self.user), {})                # a damaged value locks nobody out

    def test_an_expired_or_foreign_token_ends_nothing_and_the_cookie_is_cleared_all_the_same(self):
        response = Response()
        logout(_make_request("/api/v1/auth/logout", bearer="not-a-token"), response, db=self.db)
        self.db.refresh(self.user)
        self.assertIsNone(self.user.revoked_sessions)
        self.assertIn(f"{SESSION_COOKIE_NAME}=", response.headers["set-cookie"])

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
