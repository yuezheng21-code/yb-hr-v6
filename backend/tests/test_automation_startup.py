"""Exercise the real app lifespan and cookie login in a disposable subprocess.

Uses source-only copying, a fresh SQLite database, no inherited service secrets,
and blocked outbound networking. This is not a production/PG/browser test.
"""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest


CHILD = r'''
import asyncio
import json
import os
from pathlib import Path
import socket

network_attempts = []
def denied(*args, **kwargs):
    network_attempts.append(True)
    raise OSError("Outbound networking is disabled in startup smoke tests")
socket.socket.connect = denied
socket.socket.connect_ex = denied
socket.getaddrinfo = denied

import httpx
from sqlalchemy import inspect, select
import backend.main as main
from backend.database import SessionLocal, engine
from backend.models.automation import AutomationSubscription
assert engine.url.get_backend_name() == "sqlite"
assert Path(engine.url.database).resolve().is_relative_to(Path.cwd()), "database escaped disposable copy"
# the inherited PYTHONPATH may name the real checkout: the app under test must be the disposable copy
assert Path(main.__file__).resolve().is_relative_to(Path.cwd()), "imported the app from outside the disposable copy"

async def check():
    async with main.app.router.lifespan_context(main.app):
        # _db_ready flips before the background jobs start (backend/main.py): wait for the scheduler too, or the
        # check races the start-up sequence (failed 2 of 6 runs before this wait). A cold start takes ~14 s alone and
        # longer when the suite runs 8 workers on 4 CPUs (15 s was missed twice there): wait up to 60 s
        for _ in range(1200):
            if main._db_failed:
                raise AssertionError("app initialisation failed: " + main._db_error)
            if main._db_ready and main._automation_stop is not None:
                break
            await asyncio.sleep(0.05)
        assert main._db_ready, "app readiness deadline exceeded"
        assert main._automation_stop is not None, "automation scheduler was not started"
        assert {"automation_subscriptions", "automation_followups"} <= set(inspect(engine).get_table_names())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://smoke") as client:
            health = await client.get("/health")
            assert health.status_code == 200 and health.json()["db_ready"] is True
            response = await client.get("/api/v1/automation/templates")
            assert response.status_code == 401, response.status_code
            response = await client.post("/api/v1/auth/login", json={
                "username": "admin", "password": os.environ["ADMIN_PASSWORD"]})
            assert response.status_code == 200, response.status_code
            assert "hr7_access_token" in client.cookies, "login did not issue its session cookie"
            # Subsequent calls use the actual login cookie, no bearer fixture/dependency overrides.
            response = await client.get("/api/v1/automation/templates")
            assert response.status_code == 200, response.status_code
            rules = response.json()
            assert {x["template"] for x in rules} == {"first_attendance", "clock_cases", "materials", "onboarding_docs"}
            assert all(not x["enabled"] for x in rules), "fresh subscriptions must be opt-in"
            assert response.headers["cache-control"] == "no-store"
            path = "/api/v1/automation/templates/clock_cases"
            response = await client.put(path, json={"enabled": True, "expected_version": 0})
            assert response.status_code == 200, response.status_code
            first = response.json()
            response = await client.post(path + "/run", json={"expected_version": first["version"]})
            assert response.status_code == 200, response.status_code
            scanned = response.json()
            response = await client.get("/api/v1/automation/followups")
            assert response.status_code == 200 and response.json()["items"] == []
            response = await client.put(path, json={"enabled": False, "expected_version": scanned["version"]})
            assert response.status_code == 200 and response.json()["enabled"] is False
            with SessionLocal() as db:
                row = db.scalar(select(AutomationSubscription))
                assert row is not None and row.enabled is False and row.version == 3
        stop = main._automation_stop
    assert stop.is_set(), "lifespan shutdown did not signal the scheduler"
    assert not network_attempts, "startup flow attempted external networking"
    print("SMOKE_RESULT=" + json.dumps({"ready": True, "cookie_login": True,
        "templates": 4, "configure_run_pause": True, "scheduler_shutdown": True,
        "outbound_attempts": len(network_attempts)}))

asyncio.run(check())
'''


class AutomationStartupTests(unittest.TestCase):
    def test_full_app_startup_cookie_login_and_workflow_controls(self):
        backend = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="automation-startup-") as tmp:
            root = Path(tmp)
            # Copy only Python application source, never a developer database or .env file.
            for source in backend.rglob("*.py"):
                relative = source.relative_to(backend)
                if "tests" in relative.parts or "__pycache__" in relative.parts:
                    continue
                target = root / "backend" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            env = {key: os.environ[key] for key in
                   ("PATH", "PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH", "LANG") if key in os.environ}
            # The app selects its documented local SQLite mode when DATABASE_URL is empty.
            env.update(DATABASE_URL="",
                       JWT_SECRET=secrets.token_hex(32), ADMIN_PASSWORD=secrets.token_urlsafe(24),
                       CORS_ORIGINS="http://smoke", PYTHONDONTWRITEBYTECODE="1")
            result = subprocess.run([sys.executable, "-c", CHILD], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=120)   # ~15 s here; slow runners need room
            self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-6000:])
            markers = [x for x in result.stdout.splitlines() if x.startswith("SMOKE_RESULT=")]
            self.assertEqual(len(markers), 1, "subprocess did not complete the full smoke flow")
            report = json.loads(markers[0].split("=", 1)[1])
            self.assertTrue(report["ready"] and report["cookie_login"] and report["configure_run_pause"])
            self.assertTrue(report["scheduler_shutdown"])
            self.assertEqual(report["outbound_attempts"], 0)


if __name__ == "__main__":
    unittest.main()
