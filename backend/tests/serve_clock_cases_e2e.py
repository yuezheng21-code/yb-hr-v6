"""Local browser fixture; never import into the application.

Build frontend, then run `python -m backend.tests.serve_clock_cases_e2e`.
Only this loopback test server substitutes login. Cases use the real router,
services and SQLite fixture. No production database, credentials or mail.
"""
from pathlib import Path
from fastapi import FastAPI, Depends, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from backend.tests.test_clock_correction_cases import CaseTests
from backend.models.finance import PayrollPeriod
from backend.models.user import User
from backend.routers import clock as C


def create_app():
    from unittest import mock
    mock.patch("backend.services.prestart.gate_enabled", return_value=False).start()   # the fixture's people already work
    fixture = CaseTests()
    fixture.setUp()
    fixture.db.add(PayrollPeriod(period=fixture.day.strftime('%Y-%m'), status='closed'))
    fixture.db.commit()
    app = FastAPI()
    app.state.fixture = fixture
    app.include_router(C.router)
    app.dependency_overrides[C.get_db] = lambda: fixture.db

    def actor(request: Request):
        username = request.cookies.get('test_actor', 'wm1')
        return fixture.db.scalar(select(User).where(User.username == username)) or fixture.wm1

    app.dependency_overrides[C.get_current_user] = actor

    @app.get('/health')
    def health():
        return {'db_ready': True}

    @app.post('/api/v1/auth/refresh')
    def refresh():
        return {'access_token': 'local-browser-fixture'}

    @app.get('/api/v1/auth/me')
    def me(user=Depends(actor)):
        return {k: getattr(user, k) for k in ('id', 'username', 'role', 'display_name')}

    @app.get('/api/v1/admin/nav-layout')
    def layout():
        return {'layout': []}

    @app.get('/api/v1/messages/unread-count')
    @app.get('/api/v1/inbox/count')
    def count():
        return {'count': 0}

    @app.get('/__fixture')
    def metadata():
        return {'day': str(fixture.day), 'employee_id': fixture.y.id}

    dist = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'
    app.mount('/assets', StaticFiles(directory=dist / 'assets'), name='assets')

    @app.get('/{path:path}')
    def shell(path: str):
        # Serve known build assets or the SPA entry point, never arbitrary paths.
        target = (dist / path).resolve()
        if target.is_relative_to(dist) and target.is_file():
            return FileResponse(target)
        return FileResponse(dist / 'index.html')

    return app


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(create_app(), host='127.0.0.1', port=8765)
