"""Overseas-warehouse extension: master data & billing, inbound, outbound for all order types,
returns, value-added services, inventory control, exception centre and the PDA / console / client
portal pages. Routers live under /api/v2; the original /api/v1 endpoints stay unchanged."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import FileResponse

from ext import models  # noqa: F401  (register tables before create_all)
from ext import (ai_admin, assistant, billing, demo, i18n, inbound, inventory, labels, master, monitor, openapi, outbound, photos, platforms,
                 returns, shipping, livework, sso, transload, ui, units, vas, yard)
from ext import workorders  # 作业中枢 · 标准工单 + 文件通道 (/api/v2/work-orders)

ROUTERS = [master.router, inbound.router, outbound.router, returns.router, vas.router, inventory.router,
           billing.router, monitor.router, photos.router, labels.router, transload.router, units.router, shipping.router,
           openapi.router, openapi.open_router, platforms.router, demo.router, yard.router, ui.router, livework.router, sso.router,
           assistant.router, i18n.router, ai_admin.router]
ROUTERS.append(workorders.router)
from ext import hrsync  # noqa: E402  HR → WMS 下发通道 + 资质门禁 (/api/v2/hr-sync)
ROUTERS.append(hrsync.router)
from ext import grading, return_units  # noqa: E402  退货逐件记录 + 等级标准 (/api/v2/return-units, /api/v2/grade-standards)
ROUTERS += [grading.router, return_units.router]
from ext import platform  # noqa: E402  平台开通接口 (contract P1, /api/v1/platform; off without WMS_PLATFORM_KEY)
ROUTERS.append(platform.router)


def register(app: FastAPI) -> None:
    for router in ROUTERS:
        app.include_router(router)
    ai_admin.install(app)  # 智能体模型 settings of the signed-in warehouse apply per request (several warehouses, one deployment)

    @app.get("/pda", include_in_schema=False)
    def pda_page():
        return FileResponse("static/pda.html")

    @app.get("/console", include_in_schema=False)
    def console_page():
        return FileResponse("static/console.html")

    @app.get("/driver", include_in_schema=False)
    def driver_page():
        return FileResponse("static/driver.html")

    @app.get("/oms", include_in_schema=False)
    def oms_page():
        return FileResponse("static/oms.html")


monitor_loop = monitor.monitor_loop
integration_loop = monitor.integration_loop
