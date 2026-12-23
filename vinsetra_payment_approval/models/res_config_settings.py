from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    # The root company's: a branch has no limit of its own (account_move.py, `_vinsetra_approval_rules`).
    vinsetra_approval_limit = fields.Monetary(
        related="company_id.root_id.vinsetra_approval_limit", readonly=False, currency_field="currency_id")
    vinsetra_approver_id = fields.Many2one(related="company_id.root_id.vinsetra_approver_id", readonly=False)
