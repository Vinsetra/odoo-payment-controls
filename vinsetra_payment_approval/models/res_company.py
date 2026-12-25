"""The limit and the approver, set by an administrator.

The settings form writes them as the administrator (base/models/res_config.py, `execute`, "Only administrators can change
the settings"); a write of the company itself is open to "Access Rights" too (base/security/ir.model.access.csv,
`access_res_company_group_erp_manager`), so the company refuses them to anyone without Settings. That keeps them from
"Access Rights" only as long as it does not give itself Settings, which Odoo lets it do: a person with "Access Rights"
counts as an administrator here. A change moves the requests to the new approver, or drops them when the limit is turned
off.
"""

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .common import OPEN, PAID_BY_A_DRAFT

RULES = ("vinsetra_approval_limit", "vinsetra_approver_id")


class ResCompany(models.Model):
    _inherit = "res.company"

    vinsetra_approval_limit = fields.Monetary(
        string="Payment approval limit", currency_field="currency_id", groups="base.group_user",
        help="A vendor bill waits for the approver when the supplier's bills come to more than this in a 30-day period "
             "that holds its date. Zero turns the approval off.")
    vinsetra_approver_id = fields.Many2one(
        "res.users", string="Payment approver", domain=[("share", "=", False)], groups="base.group_user",
        help="Approves the payments of bills above the limit; never of a bill they posted last, or whose supplier, date, "
             "amount or bank account they changed after that.")

    def _vinsetra_approval_check_rights(self, vals):
        if any(name in vals for name in RULES) and not (self.env.su or self.env.user.has_group("base.group_system")):
            raise AccessError(self.env._("Only an administrator sets the payment approval limit and approver."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._vinsetra_approval_check_rights(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._vinsetra_approval_check_rights(vals)
        result = super().write(vals)
        if any(name in vals for name in RULES):
            self._vinsetra_approval_sync_open_bills()
        return result

    def _vinsetra_approval_sync_open_bills(self):
        bills = self.env["account.move"].sudo()
        for still_open in (OPEN, PAID_BY_A_DRAFT):
            bills |= bills.search([
                ("company_id", "child_of", self.ids), ("state", "=", "posted"), ("vinsetra_judged_key", "!=", False),
                *still_open])
        bills._vinsetra_approval_sync_requests()

    @api.constrains("vinsetra_approval_limit")
    def _check_vinsetra_approval_limit(self):
        for company in self:
            if company.currency_id.compare_amounts(company.vinsetra_approval_limit, 0.0) < 0:
                raise ValidationError(self.env._("The payment approval limit cannot be below zero."))
