"""Things that must happen without anyone clicking: chat alerts on escalation, referral reminders."""
import unittest
from unittest import mock

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.integration import IntegrationConfig
from backend.models.message import SystemMessage
from backend.services import notify


class _SyncThread:
    def __init__(self, target, daemon=None, name=None):
        self.target = target

    def start(self):
        self.target()


class TriggerTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_chat_push_only_to_enabled_groups(self):
        self.db.add_all([IntegrationConfig(platform="feishu", label="飞书", enabled=True, webhook_url="https://open.feishu.cn/x"),
                         IntegrationConfig(platform="wechat_work", label="企业微信", enabled=False, webhook_url="https://qyapi.weixin.qq.com/x"),
                         IntegrationConfig(platform="whatsapp", label="WhatsApp", enabled=True)])
        self.db.commit()
        sent = []

        async def fake_send(cfg, text):
            sent.append((cfg["platform"], text))

        with mock.patch.object(notify.threading, "Thread", _SyncThread), \
                mock.patch("backend.services.integration_service.platform_send", fake_send):
            self.assertEqual(notify.push_channels(self.db, "测试告警"), 1)
        self.assertEqual(sent, [("feishu", "测试告警")])

    def test_escalation_reaches_the_chat(self):
        from datetime import datetime
        from backend.models.work_job import LiveIssue
        from backend.services import live_issues
        issue = LiveIssue(key="k", category="job_overdue", severity="bad", warehouse_code="W1", title="卸柜超时", detail="",
                          status="open", first_seen=datetime.utcnow(), last_seen=datetime.utcnow())
        with mock.patch("backend.services.notify.push_channels") as push:
            live_issues._notify(self.db, issue, 2)
        self.assertIn("【升级】", push.call_args.args[1])
        self.assertEqual(self.db.scalar(select(func.count(SystemMessage.id))), 2)  # regional manager + operations director

    def test_referral_reminder_once_a_day(self):
        from backend.routers import referrals
        with mock.patch.object(referrals, "due_milestones", return_value=[{"id": 1, "referral_no": "REF-1", "next_milestone": "month1"}]):
            self.assertEqual(referrals.remind_due_milestones(self.db), 1)
            self.assertEqual(referrals.remind_due_milestones(self.db), 0)
        msg = self.db.scalar(select(SystemMessage))
        self.assertEqual((msg.recipient_role, "REF-1" in msg.body), ("hr", True))


if __name__ == "__main__":
    unittest.main()
