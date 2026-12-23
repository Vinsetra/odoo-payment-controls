from odoo import models
from odoo.exceptions import UserError

from .account_payment import NO_BANK


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def write(self, vals):
        # The payment guard checks the payments of a bank's journal when they leave draft (account_payment.py of this
        # module), and a later change of a journal's type does not run it again. So a journal with entries or payments (a
        # payment can be sent without an entry) stays of its kind: a bank journal turned into cash for a payment and back,
        # or a cash journal turned into bank, would hold a payment the guard never saw. Odoo itself lets an accounting
        # administrator change the type at any time (account/models/account_journal.py, `write`). Superuser code is held too,
        # as the payment guard holds it.
        if "type" in vals:
            def kind(journal_type):
                return "cash" if journal_type in NO_BANK else "bank" if journal_type == "bank" else "other"

            moving = self.filtered(lambda journal: kind(journal.type) != kind(vals["type"]))
            used = [("journal_id", "in", moving.ids)]
            if moving and any(self.env[model].sudo().search_count(used, limit=1)
                              for model in ("account.move", "account.payment")):
                raise UserError(self.env._(
                    "A journal with entries or payments keeps its kind (Bank, Cash or Credit Card, any other): make a new "
                    "journal of the other type instead."
                ))
        return super().write(vals)
