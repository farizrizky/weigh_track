from odoo import api, fields, models


class WeighingTapperRevisionWizard(models.TransientModel):
    _name = "wt.weighing.tapper.revision.wizard"
    _description = "Tapper Revision"

    weighing_id = fields.Many2one(
        "wt.weighing", string="Weighing", required=True, readonly=True,
        ondelete="cascade",
    )
    current_tapper_employee_id = fields.Many2one(
        "hr.employee", string="Current Tapper", required=True, readonly=True,
    )
    allowed_tapper_ids = fields.Many2many(
        "wt.tapper", compute="_compute_allowed_tapper_ids",
    )
    new_tapper_id = fields.Many2one(
        "wt.tapper", string="New Tapper", required=True,
        domain="[('id', 'in', allowed_tapper_ids)]",
    )
    reason = fields.Text(string="Revision Reason", required=True)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        weighing_id = values.get("weighing_id") or self.env.context.get("default_weighing_id")
        if weighing_id:
            weighing = self.env["wt.weighing"].browse(weighing_id)
            weighing._check_tapper_revision_access()
            if "current_tapper_employee_id" in fields_list:
                values["current_tapper_employee_id"] = weighing.tapper_employee_id.id
        return values

    @api.depends(
        "weighing_id", "weighing_id.company_id", "weighing_id.division_id",
        "weighing_id.foreman_id", "weighing_id.foreman_employee_id",
        "weighing_id.tapper_employee_id",
    )
    def _compute_allowed_tapper_ids(self):
        for wizard in self:
            wizard.allowed_tapper_ids = (
                self.env["wt.tapper"].search(wizard.weighing_id._tapper_revision_domain())
                if wizard.weighing_id else False
            )

    def action_apply(self):
        self.ensure_one()
        self.weighing_id._apply_tapper_revision(
            self.new_tapper_id, self.reason, self.current_tapper_employee_id,
        )
        return {"type": "ir.actions.act_window_close"}
