"""The lines of a posted bill, and the matches Odoo makes itself.

A bill is paid by its payable lines, so a change of a line counts as a change of its bill. The writes of the lines of a
posted bill or credit note are compared before and after (account_move.py, `_vinsetra_approval_watch`), and a write of the
open amount of a line, which Odoo computes, is refused.

`_reconcile_plan_with_sync` is Odoo's one way to match entries: it reads the amounts from their lines. The match of a credit
note with a waiting bill passes only from there (account_partial_reconcile.py). When a match leaves a difference in the
company's currency, the same method makes an entry in the exchange journal and matches it with the lines
(`_create_exchange_difference_moves`, whose entry's lines carry `reconciled_lines_ids`): it settles the bill after the match
the module allowed, so the module lets it through; an entry typed by hand in the same journal is not this call. Both methods
are private: their names start with an underscore.

That entry settles a bill as one that moves no money, so while the limit is on its lines stay as Odoo made them: no line is
added, no amount changes, and none goes to an account money moves through.
"""

from odoo import api, models
from odoo.exceptions import UserError

from .common import CREDIT_NOTE, EXCHANGE_KEY, EXCHANGING, JUDGED_TYPES, RECONCILE_KEY, RECONCILING, money_lines

COMPUTED = ("amount_residual", "amount_residual_currency", "reconciled")
# What an entry books, beside the accounts of its lines.
BOOKED = ("move_id", "balance", "debit", "credit", "amount_currency", "currency_id")


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _vinsetra_approval_check_computed(self, vals):
        if not self.env.su and any(name in vals for name in COMPUTED):
            raise UserError(self.env._("Odoo computes the open amount of a journal item; it cannot be set by hand."))

    def _vinsetra_approval_check_matched(self, vals):
        """While the limit is on, a matched line of a bill or a credit note stays in its document and with its supplier: the
        match was allowed for what the document is."""
        if self.env.su or not any(name in vals for name in ("move_id", "partner_id")):
            return
        Partner = self.env["res.partner"].sudo()
        for line in self.sudo():
            move = line.move_id
            if (move.move_type not in (*JUDGED_TYPES, CREDIT_NOTE) or not (line.matched_debit_ids or line.matched_credit_ids)
                    or not move._vinsetra_approval_limit_on()):
                continue
            new = {name: self._fields[name].convert_to_cache(vals[name], line) if name in vals else line[name].id
                   for name in ("move_id", "partner_id")}
            if (new["move_id"] != move.id or Partner.browse(new["partner_id"] or ()).commercial_partner_id
                    != line.partner_id.commercial_partner_id):
                raise UserError(self.env._(
                    "A journal item of %(document)s is matched: remove the match (Unreconcile) before you move it to another "
                    "entry or give it another partner.", document=move.display_name))

    def _vinsetra_approval_differences(self, moves):
        """Of these entries, the ones Odoo made for the exchange difference of a match of a bill, while the limit is on."""
        def of_a_bill(entry):
            matched = entry.exchange_diff_partial_ids
            bills = (matched.debit_move_id | matched.credit_move_id).move_id.filtered(lambda move: move.move_type in JUDGED_TYPES)
            return any(bill._vinsetra_approval_limit_on() for bill in bills)
        return moves.sudo().filtered(lambda move: move.move_type == "entry" and of_a_bill(move))

    def _vinsetra_approval_refuse_difference(self, entries):
        if entries:
            raise UserError(self.env._(
                "Odoo made %(entry)s for the exchange difference of a matched bill. No line can be added to it, its amounts "
                "cannot be changed, and no line can be moved to a bank, cash, credit card or outstanding payments account. To "
                "take the entry back, remove the match (Unreconcile).",
                entry=entries[0].display_name))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._vinsetra_approval_check_computed(vals)
        moves = self.env["account.move"].browse({vals["move_id"] for vals in vals_list if vals.get("move_id")})
        if not self.env.su:
            self._vinsetra_approval_refuse_difference(self._vinsetra_approval_differences(moves))
        with moves._vinsetra_approval_watch() as context:
            lines = super(AccountMoveLine, self.with_context(**context)).create(vals_list)
        return lines.with_env(self.env)

    def write(self, vals):
        self._vinsetra_approval_check_computed(vals)
        self._vinsetra_approval_check_matched(vals)
        if self.env.su and set(vals) == {"partner_id"}:
            # Odoo moves the lines of a contact to the company it joins (account/models/partner.py, `write`); res_partner.py
            # follows that.
            return super().write(vals)
        # With the document the lines are moved to, if they are.
        moves = self.move_id | self.move_id.browse(vals.get("move_id") or ())
        differences = moves.browse()
        if not self.env.su and ("account_id" in vals or any(name in vals for name in BOOKED)):
            differences = self._vinsetra_approval_differences(moves)
            if any(name in vals for name in BOOKED):
                self._vinsetra_approval_refuse_difference(differences)
        with moves._vinsetra_approval_watch() as context:
            result = super(AccountMoveLine, self.with_context(**context)).write(vals)
        if differences:
            self._vinsetra_approval_refuse_difference(money_lines(self).move_id & differences)
        return result

    def unlink(self):
        with self.move_id._vinsetra_approval_watch() as context:
            return super(AccountMoveLine, self.with_context(**context)).unlink()

    def _reconcile_plan_with_sync(self, plan_list, all_amls):
        return super(AccountMoveLine, self.with_context(**{RECONCILE_KEY: RECONCILING}))._reconcile_plan_with_sync(
            plan_list, all_amls)

    def _create_exchange_difference_moves(self, exchange_diff_values_list):
        moves = super(AccountMoveLine, self.with_context(**{EXCHANGE_KEY: EXCHANGING}))._create_exchange_difference_moves(
            exchange_diff_values_list)
        # The caller gets them in its own context, so that nothing it does later runs as this call.
        return moves.with_env(self.env)
