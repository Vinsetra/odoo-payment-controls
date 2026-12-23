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
"""

from odoo import api, models
from odoo.exceptions import UserError

from .common import EXCHANGE_KEY, EXCHANGING, RECONCILE_KEY, RECONCILING

COMPUTED = ("amount_residual", "amount_residual_currency", "reconciled")


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _vinsetra_approval_check_computed(self, vals):
        if not self.env.su and any(name in vals for name in COMPUTED):
            raise UserError(self.env._("Odoo computes the open amount of a journal item; it cannot be set by hand."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._vinsetra_approval_check_computed(vals)
        moves = self.env["account.move"].browse({vals["move_id"] for vals in vals_list if vals.get("move_id")})
        with moves._vinsetra_approval_watch() as context:
            lines = super(AccountMoveLine, self.with_context(**context)).create(vals_list)
        return lines.with_env(self.env)

    def write(self, vals):
        self._vinsetra_approval_check_computed(vals)
        if self.env.su and set(vals) == {"partner_id"}:
            # Odoo moves the lines of a contact to the company it joins (account/models/partner.py, `write`); res_partner.py
            # follows that.
            return super().write(vals)
        with self.move_id._vinsetra_approval_watch() as context:
            return super(AccountMoveLine, self.with_context(**context)).write(vals)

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
