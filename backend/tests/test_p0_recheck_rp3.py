"""复查 R-P3：装卸柜推送（/api/v1/ext/containers）按记录的作业日认人。

离职员工最后一个工作日（11-02）的柜，第二天（11-03）才推，工人写的是他的操作员别名（valid_until = 11-02）→ 照样认得出、
挂到柜记录上。以前 external.py 调 matcher.employee(key, key) 不带日期，按「今天」判断别名已过期，这个工人认不出，他那一份
要人工处理。只用 HEAD 上就有的接口：在 HEAD 上这个测试失败。"""
import json
import unittest
from datetime import date
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 - register every table
from backend.database import Base
from backend.models.container import ContainerRecord
from backend.models.employee import Employee
from backend.models.operation import IngestSource, OperatorAlias
from backend.models.warehouse import Warehouse
from backend.routers import external as X
from backend.routers.operations import _hash_key

KEY = "container-key-rp3"


class ContainerWorkDateTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        db = self.db = sessionmaker(bind=self.engine)()
        db.add(Warehouse(code="W1", name="Essen", status="active"))
        self.lea = Employee(emp_no="YB-2026-040", name="Lea Leaver", status="inactive", source_type="own",
                            primary_warehouse="W1", leave_date=date(2026, 11, 2))
        db.add(self.lea)
        db.add(IngestSource(name="卸柜软件", system="container_app", key_prefix="k", key_hash=_hash_key(KEY),
                            default_warehouse="W1", enabled=True, scopes="containers:write"))
        db.flush()
        db.add(OperatorAlias(system="container_app", alias="lea-01", employee_id=self.lea.id, valid_until=date(2026, 11, 2)))
        db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def push(self, ext, day):
        return X.push_containers(payload={"records": [{"external_id": ext, "container_no": "MSKU1234567", "work_date": day,
                                                       "container_type": "40HC", "workers": ["lea-01"]}]},
                                 x_api_key=KEY, dry_run=False, db=self.db)

    def test_the_record_date_decides_an_alias_of_a_leaver(self):
        with mock.patch("backend.services.access.business_date", return_value=date(2026, 11, 3)):
            out = self.push("C-1", "2026-11-02")
            self.assertEqual((out["created"], out["warnings"], out["errors"]), (1, [], []))
            record = self.db.scalar(select(ContainerRecord).where(ContainerRecord.work_date == date(2026, 11, 2)))
            self.assertEqual(json.loads(record.worker_ids), [self.lea.id])
            # a container of the day after the last day: the alias no longer stands for her
            out = self.push("C-2", "2026-11-03")
            self.assertEqual(out["warnings"][0]["unmatched_workers"], ["lea-01"])


if __name__ == "__main__":
    unittest.main()
