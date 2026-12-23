"""The number of a bank account an approval was given on.

An approval names the recipient bank account of the bill, the record and its number (account_move.py,
`_vinsetra_approval_given_key`). A new number on the same record is another recipient: the posted bills that name the account
need a new approval where they needed one, and the person who changed the number does not give it. A settled bill counts too,
for its match can be removed. The other details of an account, and who may trust it, are the subject of Bank Account Guard
(vinsetra_account_bank_guard).
"""

from odoo import models

NUMBER = ("acc_number", "sanitized_acc_number")


class ResPartnerBank(models.Model):
    _inherit = "res.partner.bank"

    def write(self, vals):
        if not any(name in vals for name in NUMBER):
            return super().write(vals)
        bills = self.env["account.move"].sudo().search([
            ("partner_bank_id", "in", self.ids), ("state", "=", "posted"), ("vinsetra_judged_key", "!=", False)])
        before = {bill.id: bill._vinsetra_approval_given_key() for bill in bills}
        result = super().write(vals)
        bills.filtered(
            lambda bill: bill._vinsetra_approval_given_key() != before[bill.id])._vinsetra_approval_note_changer()
        return result
