"""An approver who can act again gets the requests.

A request is made for an approver who is active, may open vendor bills and has the bill's company among the allowed ones
(account_move.py, `_vinsetra_approval_sync_requests`); a write of the user's companies, groups or archiving changes whom Odoo
may ask.
"""

from odoo import models


class ResUsers(models.Model):
    _inherit = "res.users"

    def write(self, vals):
        result = super().write(vals)
        if any(name in vals for name in ("active", "company_ids", "group_ids")):
            companies = self.env["res.company"].sudo().search([("vinsetra_approver_id", "in", self.ids)])
            companies._vinsetra_approval_sync_open_bills()
        return result
