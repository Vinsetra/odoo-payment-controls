"""Nothing but a credit note of the same supplier is matched with a bill that waits for approval or is not posted yet.

The hold on payments (account_payment.py) stops a payment that leaves draft while a bill waits. Money can reach a bill
by other ways: a payment sent before the bill was posted, an entry typed by hand, a bank statement line, and a payment made
for a draft bill (account/models/account_move.py, `action_force_register_payment`). Each of them pays the bill only by a match
of its line with a payable line of the bill, which makes a partial reconcile (account/models/account_move_line.py,
`reconcile`). This refuses such a partial while the bill waits or is a draft, judged as the bill was before the match; what a
payable line is does not depend on the type its account has at that moment. Two counterparts are let through:

- a credit note of the bill's supplier (its commercial entity) that books no money (no line on an account money moves
  through, common.py, `money_lines`), matched by Odoo's own reconciliation, which takes no more than the note leaves open: it
  lowers what is owed. While it is a draft the bill still waits, and its posting is judged again, after the bills posted with
  it (account_move.py, `_vinsetra_approval_judge`);
- the exchange difference entry Odoo makes for a match it allowed, recognised by the context Odoo makes it in
  (account_move_line.py), not by its journal: an entry can be typed by hand in the exchange journal too.

While the limit is on, a match with a bill is made by Odoo's own reconciliation only, which reads the amounts from the
journal items.

A payment matched with a bill goes to the bill's supplier, and with an approved bill to the bank account of the approval
(account_move.py, `_vinsetra_approval_check_payments`).

Nobody rewrites a match: Odoo never does, and a match of a credit note could be moved to a payment. Nobody names its exchange
difference entry or takes the name off: Odoo writes it as it reconciles (account/models/account_move_line.py,
`_reconcile_plan_with_sync`), an entry named so does not count as money (account_move.py, `_vinsetra_approval_books_nothing`),
and its lines stay as they are (account_move_line.py, `_vinsetra_approval_differences`).

After a match and after an unmatch, the requests follow the bills on both sides: a credit note can settle a waiting bill.
"""

from odoo import api, models
from odoo.exceptions import UserError

from .common import JUDGED_TYPES, exchanging, reconciling

FIXED = ("debit_move_id", "credit_move_id", "amount", "debit_amount_currency", "credit_amount_currency")


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    @api.model
    def _vinsetra_approval_check_match(self, line, other):
        bill, counterpart = line.move_id, other.move_id
        if bill.move_type not in JUDGED_TYPES or line not in bill._vinsetra_approval_owed():
            return
        if exchanging(self.env) or reconciling(self.env) and counterpart._vinsetra_approval_lowers(bill):
            return
        bill._vinsetra_approval_check_money(counterpart)
        if not reconciling(self.env) and bill._vinsetra_approval_limit_on():
            raise UserError(self.env._(
                "%(entry)s cannot be matched with bill %(bill)s by a match typed as a record: reconcile their journal items.",
                entry=counterpart.display_name, bill=bill.display_name))
        # The payment by both of its links: the one on the entry (`origin_payment_id`) can be taken off for the match.
        bill._vinsetra_approval_check_payments(counterpart.origin_payment_id | counterpart.payment_ids, matching=True)

    def _vinsetra_approval_check_exchange(self, vals):
        if self.exchange_move_id or vals.get("exchange_move_id"):
            raise UserError(self.env._("Odoo records the exchange difference entry of a match; it cannot be set by hand."))

    @api.model_create_multi
    def create(self, vals_list):
        Line = self.env["account.move.line"].sudo()
        # With the default values, as Odoo will add them: a default_ key of the caller's context can name a line.
        vals_list = [self._add_missing_default_values(vals) for vals in vals_list]
        for vals in vals_list:
            self._vinsetra_approval_check_exchange(vals)
            debit = Line.browse(vals.get("debit_move_id") or [])
            credit = Line.browse(vals.get("credit_move_id") or [])
            self._vinsetra_approval_check_match(debit, credit)
            self._vinsetra_approval_check_match(credit, debit)
        partials = super().create(vals_list)
        moves = (partials.debit_move_id.move_id | partials.credit_move_id.move_id).sudo()
        moves.filtered(lambda move: move.vinsetra_judged_key)._vinsetra_approval_sync_requests()
        return partials

    def write(self, vals):
        if any(name in vals for name in FIXED):
            raise UserError(self.env._("A match of journal items is not rewritten: remove it and match the items again."))
        if "exchange_move_id" in vals and not reconciling(self.env):
            self._vinsetra_approval_check_exchange(vals)
        return super().write(vals)

    def unlink(self):
        moves = (self.debit_move_id.move_id | self.credit_move_id.move_id).sudo()
        result = super().unlink()
        moves.exists().filtered(lambda move: move.vinsetra_judged_key)._vinsetra_approval_sync_requests()
        return result
