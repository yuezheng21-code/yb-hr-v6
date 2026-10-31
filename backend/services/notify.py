"""Push a short text to the team chat groups that are switched on in 集成管理 (飞书, 企业微信).
Used for alerts that must reach people who are not looking at the system; never blocks the caller
and never fails it (a chat that is down must not stop an escalation from being recorded)."""
from __future__ import annotations

import asyncio
import json
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

CHAT_PLATFORMS = ("feishu", "wechat_work")


def push_channels(db: Session, text: str) -> int:
    """Sends in the background; returns how many channels it was sent to."""
    from backend.models.integration import IntegrationConfig
    from backend.routers.integrations import _cfg_dict
    from backend.services import integration_service as svc
    configs = []
    for cfg in db.scalars(select(IntegrationConfig).where(IntegrationConfig.platform.in_(CHAT_PLATFORMS),
                                                          IntegrationConfig.enabled.is_(True))).all():
        d = _cfg_dict(cfg, hide_secrets=False)
        try:
            d["extra_config"] = json.loads(cfg.extra_config or "{}")
        except (TypeError, ValueError):
            d["extra_config"] = {}
        configs.append(d)

    def run():
        for d in configs:
            try:
                asyncio.run(svc.platform_send(d, text))
            except Exception as exc:  # noqa: BLE001 — a chat being down is only logged
                print(f"⚠ chat push to {d.get('platform')} failed: {type(exc).__name__}: {exc}")

    if configs:
        threading.Thread(target=run, daemon=True).start()
    return len(configs)
