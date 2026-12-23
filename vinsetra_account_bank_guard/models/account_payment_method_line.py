"""The accounts of a journal's payment methods, which tell the payment guard where the banks' money is.

A payment method can name an outstanding account (`payment_account_id`), and Odoo books the journal's payments on it. The guard
reads these accounts to tell a bank's money from a cash journal's own (account_payment.py, `_vinsetra_money_out`). So only a
person with the right Accounting / Administrator or an administrator of the database, as for the journal itself, names,
moves or removes an account here; the rest of a payment method stays as Odoo has it.
"""

from odoo import api, models
from odoo.exceptions import AccessError


class AccountPaymentMethodLine(models.Model):
    _inherit = "account.payment.method.line"

    def _vinsetra_check_accounts(self):
        """Refuses the change of the accounts of these payment methods to anybody without the right Accounting /
        Administrator. A Settings administrator passes too, for they can give themselves the right: Odoo makes the payment
        method of a payment provider as the person who sets the provider up (account_payment/models/payment_provider.py,
        `_ensure_payment_method_line`)."""
        user = self.env.user
        if self and not self.env.su and not (
                user.has_group("account.group_account_manager") or user.has_group("base.group_system")):
            raise AccessError(self.env._(
                "Only a person with the right 'Accounting / Administrator', or an administrator of the database, changes the "
                "accounts of a journal's payment methods."))

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        # Read after the create: a default_ key of the caller's context can name an account too.
        lines.filtered("payment_account_id")._vinsetra_check_accounts()
        return lines

    def write(self, vals):
        def stored(name):
            """What Odoo will store: a number with a fraction, which JSON can carry, is no record to it."""
            return self._fields[name].convert_to_cache(vals[name], self) or False

        changed = self.browse()
        if "payment_account_id" in vals:
            changed |= self.filtered(lambda line: line.payment_account_id.id != stored("payment_account_id"))
        if "journal_id" in vals:
            changed |= self.filtered(
                lambda line: line.payment_account_id and line.journal_id.id != stored("journal_id"))
        changed._vinsetra_check_accounts()
        return super().write(vals)

    def unlink(self):
        self.filtered("payment_account_id")._vinsetra_check_accounts()
        return super().unlink()
