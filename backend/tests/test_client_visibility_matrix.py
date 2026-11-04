"""T-05 (issue #128): what a client account can see — every delivery model × single-customer / shared site × bound /
unbound account, over every client-facing surface: /client-bi/overview, /client-bi/warehouses, /client-bi/export (csv,
operations and settlement), the client's verification list.

Rules (实施总计划 0.7 / 0.9, K17):
- no surface shows an employee number, for any model
- Werkvertrag / Dienstvertrag: no employee names, no hours, no headcount, no verification cases for the client
- AÜG: the per-person side stays (names and hours for the Stundennachweis), never the employee number
- a shared site shows only the account's own customer; an unbound account there sees nothing
The existing ClientScopeTests (test_billing_gate_per_model.py) cover the shared-site Werk/AÜG pair; this matrix adds
Dienstvertrag, the employee number on AÜG surfaces, the single-customer site per model and the other surfaces."""
import io
import json
from datetime import date

from fastapi import HTTPException

from backend.models.domain import ClientAccountCustomer, CustomerWarehouseLink, WorkAssignment
from backend.models.employee import Employee
from backend.models.finance import Customer
from backend.models.user import User
from backend.models.warehouse import Warehouse
from backend.routers import client_bi as BI
from backend.tests.test_billing_gate_per_model import Base08

MODELS = ("werkvertrag", "dienstvertrag", "aueg")
HIDDEN = ("werkvertrag", "dienstvertrag")


class ClientVisibilityMatrixTests(Base08):
    def setUp(self):
        super().setUp()
        self.db.add(Warehouse(code="W3", name="Bochum", status="active"))
        self.db.flush()
        self.sites = {}
        for k, model in enumerate(MODELS):
            # one customer of this model alone at its own site W3x, and the same model at the shared W1 next to Temu (AÜG)
            single = f"S{k}"
            self.db.add(Warehouse(code=single, name=f"Single {k}", status="active"))
            cust = Customer(name=f"Kunde {model}", email=f"{model}@example.com", warehouse_codes=f"{single},W1", is_active=True)
            self.db.add(cust)
            self.db.flush()
            self.db.add_all([CustomerWarehouseLink(customer_id=cust.id, warehouse_code=single),
                             CustomerWarehouseLink(customer_id=cust.id, warehouse_code="W1")])
            self.db.flush()
            _, pkg_single = self.package(cust, model, f"{model[:3].upper()}-S", single)
            _, pkg_shared = self.package(cust, model, f"{model[:3].upper()}-W1", "W1")
            emp = Employee(emp_no=f"YB-2026-9{k}1", name=f"Person {model}", status="active", source_type="own",
                           primary_warehouse=single)
            self.db.add(emp)
            self.db.flush()
            placements = {}
            for pkg in (pkg_single, pkg_shared):
                a = WorkAssignment(employee_id=emp.id, work_package_id=pkg.id, warehouse_code=pkg.warehouse_code,
                                   effective_from=date(2026, 1, 1), status="active")
                self.db.add(a)
                self.db.flush()
                placements[pkg.id] = a
            bound = User(username=f"c-{model}", password_hash="x", display_name=f"Client {model}", role="client",
                         client_warehouses=f"{single},W1")
            unbound = User(username=f"u-{model}", password_hash="x", display_name=f"Unbound {model}", role="client",
                           client_warehouses=f"{single},W1")
            self.db.add_all([bound, unbound])
            self.db.flush()
            self.db.add(ClientAccountCustomer(user_id=bound.id, customer_id=cust.id))
            for pkg in (pkg_single, pkg_shared):
                a = placements[pkg.id]
                log = self.op(emp, pkg, 40, client=cust.name, hours=4.0, work_assignment_id=a.id)
                self.close("operation", log.id, client="confirmed" if model == "aueg" else None)
                self.timesheet(emp, pkg, assignment=a)
            self.sites[model] = {"single": single, "customer": cust, "emp": emp, "bound": bound, "unbound": unbound}
        self.db.commit()

    # ── surfaces ────────────────────────────────────────────────────────────────────────────────────────────────────
    def surfaces(self, user, warehouse):
        out = {"overview": json.dumps(self.bi(user, warehouse), ensure_ascii=False, default=str),
               "warehouses": json.dumps(BI.my_warehouses(user=user, db=self.db), ensure_ascii=False, default=str),
               "verifications": json.dumps(self.client_list(user), ensure_ascii=False, default=str)}
        # T-08: every export format, and every granularity of the operations report
        for report, granularities in (("operations", ("summary", "operation", "daily_operation")), ("settlement", (None,))):
            for fmt in ("csv", "xlsx", "pdf"):
                for gran in granularities:
                    key = f"export_{report}" + ("" if fmt == "csv" and gran in ("operation", None) else f"_{fmt}_{gran}")
                    try:
                        resp = BI.export(warehouse=warehouse, date_from="2026-10-01", date_to="2026-10-31", report=report,
                                         export_format=fmt, granularity=gran, customer_id=None, user=user, db=self.db)
                    except HTTPException as exc:   # a granularity the site's export profile does not offer: nothing sent
                        out[key] = f"refused {exc.status_code}"
                        continue
                    out[key] = self.as_text(resp.body, fmt)
        return out

    @staticmethod
    def as_text(body: bytes, fmt: str) -> str:
        if fmt == "csv":
            return body.decode("utf-8-sig")
        if fmt == "xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(body), read_only=True)
            return "\n".join(",".join("" if v is None else str(v) for v in row)
                             for ws in wb.worksheets for row in ws.iter_rows(values_only=True))
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(body)).pages)

    def test_no_surface_ever_shows_an_employee_number(self):
        numbers = [s["emp"].emp_no for s in self.sites.values()] + [self.ann.emp_no, self.bob.emp_no]
        for model, s in self.sites.items():
            for warehouse in (s["single"], "W1"):
                for name, text in self.surfaces(s["bound"], warehouse).items():
                    for no in numbers:
                        with self.subTest(model=model, warehouse=warehouse, surface=name, emp_no=no):
                            self.assertNotIn(no, text)

    def test_werk_and_dienst_show_no_names_hours_headcount_or_cases(self):
        for model in HIDDEN:
            s = self.sites[model]
            for warehouse in (s["single"], "W1"):
                got = self.surfaces(s["bound"], warehouse)
                for name, text in got.items():
                    with self.subTest(model=model, warehouse=warehouse, surface=name):
                        self.assertNotIn(s["emp"].name, text)
                        self.assertNotIn("Ann Werk", text)
                overview = self.bi(s["bound"], warehouse)
                with self.subTest(model=model, warehouse=warehouse, surface="overview keys"):
                    self.assertFalse(overview["labour_visible"])
                    blob = got["overview"]
                    for key in ("headcount", "total_hours", "\"hours\"", "uph", "avg_team", "client_amount"):
                        self.assertNotIn(key, blob)
                    self.assertEqual(json.loads(got["verifications"])["total"], 0)
                    self.assertNotIn("工时", got["export_operations"].splitlines()[0])
                for key, text in got.items():   # T-08: every export format and granularity, whole text
                    if key.startswith("export") and not text.startswith("refused"):
                        with self.subTest(model=model, warehouse=warehouse, surface=key, check="no hours / UPH"):
                            self.assertTrue(text.strip())
                            for word in ("统计工时", "时产", "效率"):
                                self.assertNotIn(word, text)

    def test_aueg_keeps_the_per_person_hours_without_the_number(self):
        s = self.sites["aueg"]
        overview = self.bi(s["bound"], s["single"])
        self.assertTrue(overview["labour_visible"])
        self.assertEqual(overview["kpi"]["total_hours"], 4.0)
        cases = self.client_list(s["bound"])
        self.assertGreater(cases["total"], 0)
        self.assertNotIn(s["emp"].emp_no, json.dumps(cases, ensure_ascii=False, default=str))

    def test_shared_site_holds_only_the_own_customer_and_unbound_sees_nothing(self):
        for model, s in self.sites.items():
            own = s["customer"].name
            others = [o["customer"].name for m, o in self.sites.items() if m != model] + ["Temu", "Amazon"]
            got = self.surfaces(s["bound"], "W1")
            for name, text in got.items():
                for other in others:
                    if other in own:
                        continue
                    with self.subTest(model=model, surface=name, other=other):
                        self.assertNotIn(other, text)
            unbound = self.bi(s["unbound"], "W1")
            with self.subTest(model=model, surface="unbound overview"):
                self.assertEqual(unbound["kpi"]["qty"], 0)
                # its own single-customer site stays visible (legacy accounts); nothing of the shared W1
                self.assertEqual([i for i in self.client_list(s["unbound"])["items"] if i.get("warehouse_code") == "W1"], [])
            # the single-customer site: the unbound account still sees that customer's figures (legacy accounts)
            with self.subTest(model=model, surface="unbound single site"):
                self.assertEqual(self.bi(s["unbound"], s["single"])["kpi"]["qty"], 40.0)

    def test_the_own_figures_are_there(self):
        for model, s in self.sites.items():
            with self.subTest(model=model):
                self.assertEqual(self.bi(s["bound"], s["single"])["kpi"]["qty"], 40.0)
                self.assertEqual(self.bi(s["bound"], "W1")["kpi"]["qty"], 40.0)
