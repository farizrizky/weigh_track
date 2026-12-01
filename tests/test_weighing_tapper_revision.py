from datetime import datetime, time

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, tagged
from odoo.tests.common import new_test_user

from .production_receipt_helpers import configure_report_receipts


@tagged("post_install", "-at_install")
class TestWeighingTapperRevision(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create({"name": "Tapper Revision QA"})
        cls.env = cls.env(context={
            **cls.env.context, "allowed_company_ids": cls.company.ids, "lang": "en_US",
        })
        cls.estate = cls.env["wt.estate"].create({
            "name": "Revision QA", "code": "REV", "company_id": cls.company.id,
        })
        cls.division = cls.env["wt.division"].create({
            "name": "Revision QA", "code": "REV", "estate_id": cls.estate.id,
        })
        cls.setup = configure_report_receipts(cls.env, cls.company, cls.estate, cls.division)
        job = cls.env["hr.job"].create({"name": "Revision Job", "company_id": cls.company.id})
        cls.env["wt.employee.role"].create([
            {"company_id": cls.company.id, "role": role, "job_id": job.id}
            for role in ("tapper", "foreman", "clerk", "operator")
        ])
        employees = cls.env["hr.employee"].create([
            {"name": name, "company_id": cls.company.id, "job_id": job.id,
             "barcode": "REV-%s" % index}
            for index, name in enumerate(("Old Tapper", "New Tapper", "Foreman", "Clerk"))
        ])
        cls.foreman = cls.env["wt.foreman"].create({
            "employee_id": employees[2].id, "division_id": cls.division.id,
        })
        cls.clerk = employees[3]
        cls.division.clerk_id = cls.clerk
        cls.device = cls.env["wt.device"].create({
            "name": "Revision Device", "device_id": "revision-qa-device",
            "company_id": cls.company.id, "employee_id": cls.clerk.id, "status": "active",
        })
        cls.tappers = cls.env["wt.tapper"].create([
            {"employee_id": employee.id, "foreman_id": cls.foreman.id}
            for employee in employees[:2]
        ])
        cls.admin = new_test_user(
            cls.env, login="revision_admin", groups="weightrack.group_admin",
            company_id=cls.company.id, company_ids=[(6, 0, cls.company.ids)],
        )
        cls.viewer = new_test_user(
            cls.env, login="revision_viewer", groups="weightrack.group_report_viewer",
            company_id=cls.company.id, company_ids=[(6, 0, cls.company.ids)],
        )

    def _validated_weighing(self, source="manual"):
        today = fields.Date.today()
        weighing = self.env["wt.weighing"].create({
            "company_id": self.company.id, "division_id": self.division.id,
            "weighing_location_id": self.setup["location"].id,
            "receipt_rule_id": self.setup["rule"].id,
            "production_date": today, "weighing_date": datetime.combine(today, time(8)),
            "operator_employee_id": self.clerk.id, "clerk_employee_id": self.clerk.id,
            "foreman_id": self.foreman.id, "foreman_employee_id": self.foreman.employee_id.id,
            "tapper_id": self.tappers[0].id, "tapper_employee_id": self.tappers[0].employee_id.id,
            "total_bag": 1, "production_weight": 100, "reject_weight": 15, "net_weight": 85,
            "data_source": source, "device_snapshot_json": '{"original": "payload"}',
            "local_id": "revision-api", "device_id": self.device.device_id,
            "device_record_id": self.device.id,
        })
        receipt = self.env["wt.production.receipt"].create({
            "company_id": self.company.id, "division_id": self.division.id,
            "production_date": today, "received_date": today,
            "product_id": self.setup["product"].id,
            "warehouse_id": self.setup["warehouse"].id,
            "operation_type_id": self.setup["warehouse"].in_type_id.id,
            "location_id": self.setup["warehouse"].lot_stock_id.id,
            "clerk_employee_id": self.clerk.id,
        })
        receipt.action_process()
        receipt.action_validate()
        return weighing, receipt

    def _wizard(self, weighing, tapper=None, reason="Wrong badge selected"):
        return self.env["wt.weighing.tapper.revision.wizard"].with_user(self.admin).with_context(
            default_weighing_id=weighing.id,
        ).create({"new_tapper_id": (tapper or self.tappers[1]).id, "reason": reason})

    def _stock_snapshot(self):
        domain = [("product_id", "=", self.setup["product"].id)]
        return {
            "moves": self.env["stock.move"].search(domain, order="id").read([
                "state", "quantity", "product_uom_qty", "location_id", "location_dest_id",
            ]),
            "lines": self.env["stock.move.line"].search(domain, order="id").read([
                "lot_id", "quantity", "location_id", "location_dest_id",
            ]),
            "quants": self.env["stock.quant"].search(domain, order="id").read([
                "lot_id", "location_id", "quantity", "reserved_quantity",
            ]),
        }

    def _assert_revision_preserves_inventory(self, source):
        weighing, receipt = self._validated_weighing(source)
        stock_before = self._stock_snapshot()
        source_snapshots = (weighing.device_snapshot_json, weighing.odoo_snapshot_json)
        lot = receipt.line_ids.lot_id
        self._wizard(weighing, reason="Wrong badge <script>alert(1)</script>").action_apply()
        self.assertEqual(weighing.tapper_id, self.tappers[1])
        self.assertEqual(weighing.tapper_employee_id, self.tappers[1].employee_id)
        self.assertEqual(receipt.line_ids.tapper_employee_id, self.tappers[1].employee_id)
        self.assertEqual(weighing.state, "receipt_validated")
        self.assertEqual(receipt.state, "validated")
        self.assertEqual(receipt.total_stock_weight, 85)
        self.assertEqual(receipt.line_ids.lot_id, lot)
        self.assertEqual(self._stock_snapshot(), stock_before)
        self.assertEqual((weighing.device_snapshot_json, weighing.odoo_snapshot_json), source_snapshots)
        self.assertFalse(weighing.has_data_problem)
        if source == "api":
            result = self.env["wt.weighing.service"]._process_weighing_item(
                {"local_id": weighing.local_id, "tapper": {"id": self.tappers[0].id}},
                {}, self.device, self.env.user, False, False, False,
            )
            self.assertEqual(result["status"], "duplicate")
            self.assertEqual(weighing.tapper_id, self.tappers[1])
        for record in (weighing, receipt):
            messages = record.message_ids.filtered(lambda message: "Wrong badge" in str(message.body))
            self.assertEqual(len(messages), 1)
            self.assertIn("Old Tapper", messages.body)
            self.assertIn("New Tapper", messages.body)
            self.assertIn("&lt;script&gt;", messages.body)
            self.assertEqual(messages.author_id, self.admin.partner_id)
        for tapper, expected in zip(self.tappers, (0, 85)):
            report = self.env["wt.tapper.production.total.report.wizard"].new({
                "company_id": self.company.id, "division_id": self.division.id,
                "date_start": weighing.production_date, "date_end": weighing.production_date,
                "tapper_id": tapper.id,
            })
            self.assertEqual(report._prepare_report_data()["total_production"], expected)
            response = self.env["wt.api.tapper.weighing.service"].pull_tapper_weighing({
                "badge_id": tapper.employee_id.barcode,
            })
            ids = [row["id"] for row in response["data"]["weighings"]]
            self.assertEqual(weighing.id in ids, bool(expected))

    def test_manual_revision_preserves_inventory_and_updates_attribution(self):
        self._assert_revision_preserves_inventory("manual")

    def test_api_revision_preserves_inventory_and_updates_attribution(self):
        self._assert_revision_preserves_inventory("api")

    def test_form_and_regular_write_lock(self):
        weighing, _receipt = self._validated_weighing()
        action = weighing.with_user(self.admin).action_open_tapper_revision()
        with Form(
            self.env[action["res_model"]].with_user(self.admin).with_context(**action["context"]),
            view="weightrack.view_wt_weighing_tapper_revision_wizard_form",
        ) as form:
            self.assertEqual(form.current_tapper_employee_id, self.tappers[0].employee_id)
            form.new_tapper_id = self.tappers[1]
            form.reason = "Form revision"
        form.record.action_apply()
        for values in ({"tapper_employee_id": self.tappers[0].employee_id.id}, {"net_weight": 999}):
            with self.assertRaises(ValidationError):
                weighing.with_user(self.admin).write(values)

    def test_reason_same_tapper_and_stale_wizard_rejected(self):
        weighing, _receipt = self._validated_weighing()
        for reason in ("", "   \n "):
            with self.assertRaisesRegex(ValidationError, "reason is required"):
                self.env["wt.weighing.tapper.revision.wizard"].with_user(self.admin).new({
                    "weighing_id": weighing.id,
                    "current_tapper_employee_id": weighing.tapper_employee_id.id,
                    "new_tapper_id": self.tappers[1].id,
                    "reason": reason,
                }).action_apply()
        with self.assertRaisesRegex(ValidationError, "must differ"):
            self._wizard(weighing, tapper=self.tappers[0]).action_apply()
        stale = self._wizard(weighing)
        self._wizard(weighing).action_apply()
        with self.assertRaisesRegex(ValidationError, "has changed"):
            stale.action_apply()

    def test_invalid_scope_inactive_employee_and_job_rejected(self):
        weighing, _receipt = self._validated_weighing()
        tapper = self.tappers[1]
        division = self.env["wt.division"].create({
            "name": "Other", "code": "OTHER", "estate_id": self.estate.id,
        })
        foreman = self.env["wt.foreman"].create({
            "employee_id": self.foreman.employee_id.id, "division_id": division.id,
        })
        for values in ({"active": False}, {"foreman_id": False}, {"foreman_id": foreman.id}):
            with self.subTest(values=values), self.env.cr.savepoint():
                original = {key: tapper[key].id if key == "foreman_id" else tapper[key] for key in values}
                tapper.write(values)
                with self.assertRaisesRegex(ValidationError, "same company, division and foreman"):
                    self._wizard(weighing).action_apply()
                tapper.write(original)
        for values in ({"active": False}, {"job_id": False}):
            with self.subTest(values=values), self.env.cr.savepoint():
                original = {key: tapper.employee_id[key].id if key == "job_id" else tapper.employee_id[key] for key in values}
                tapper.employee_id.write(values)
                with self.assertRaises(ValidationError):
                    self._wizard(weighing).action_apply()
                tapper.employee_id.write(original)
        self.assertEqual(weighing.tapper_id, self.tappers[0])

    def test_access_and_receipt_state_checked_on_apply(self):
        weighing, receipt = self._validated_weighing()
        wizard = self._wizard(weighing)
        with self.assertRaises(AccessError):
            weighing.with_user(self.viewer).action_open_tapper_revision()
        with self.assertRaises(AccessError):
            wizard.with_user(self.viewer).action_apply()
        receipt.action_confirm_cancel("Cancelled while wizard was open")
        with self.assertRaisesRegex(ValidationError, "validated Production Receipt"):
            wizard.action_apply()
