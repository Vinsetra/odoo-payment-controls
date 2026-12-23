"""The merge of contacts, the accounts it moves and the payments that left draft.

When a source contact's account has the number of one of the destination's accounts, the merge moves everything that names
the source account onto the destination's, payments included, by SQL, and deletes the source account
(base/wizard/base_partner_merge.py, `_merge_bank_accounts`, `_update_foreign_keys_generic`). No constraint of the payment
runs, and the destination's account may have another clearing number, bank or holder, and no trust. The payments that now
name another account are held to the guard's rule after the merge, and a refusal rolls the whole merge back. A payment that
keeps its account is not judged, even if that account is not trusted.

The merge moves a source contact's other accounts to the destination, archived ones too. Each account it puts under another
contact is un-trusted, its author the person who merged: the active ones by this module's `write` (res_partner_bank.py), the
archived ones here.

A company of this database is known by its contact, and its contact receives a payment that names no account
(account_payment.py, `_vinsetra_refusal`) and has its accounts trusted by one person (res_partner_bank.py,
`_vinsetra_own_company`). Merged with a supplier's, the supplier would be the company, so only an administrator merges the two.

A payment that left draft keeps its account through the merge, and the SQL moves its payee to the destination with it: the
recipient it records (account_payment.py, `SENT_TO`) follows, so that the payment is not judged again for an account the
merge un-trusted.
"""

from odoo import Command, models
from odoo.exceptions import UserError

from .account_payment import SENT_TO
from .res_partner_bank import EDITORS, ENTERED_BY, LEFT, company_partners, two_people_binds


class BasePartnerMergeAutomaticWizard(models.TransientModel):
    _inherit = "base.partner.merge.automatic.wizard"

    def _merge(self, partner_ids, dst_partner=None, extra_checks=True):
        merged = self.env["res.partner"].browse(partner_ids)
        own = merged & company_partners(self.env)
        if own and merged - own and two_people_binds(self.env):
            raise UserError(self.env._(
                "%(company)s is a company of this database: only an administrator merges its contact with another.",
                company=own[0].display_name))
        accounts = self.env["res.partner.bank"].sudo().with_context(active_test=False).search([
            ("partner_id", "in", list(partner_ids)),
        ])
        holders = {account.id: account.partner_id.id for account in accounts}
        payments = self.env["account.payment"].sudo().search([("partner_bank_id", "in", accounts.ids), *LEFT])
        named = {payment.id: payment.partner_bank_id.id for payment in payments}
        checked = payments.filtered(lambda payment: payment[SENT_TO] == payment._vinsetra_recipient())
        result = super()._merge(partner_ids, dst_partner=dst_partner, extra_checks=extra_checks)
        # Odoo empties the cache before each of its SQL passes, not after the last one (`_update_foreign_keys_generic`):
        # what follows reads what the database holds now.
        self.env.invalidate_all()
        moved = accounts.exists().filtered(lambda account: account.partner_id.id != holders[account.id])
        if moved:
            moved.write({"allow_out_payment": False, ENTERED_BY: self.env.uid, EDITORS: [Command.link(self.env.uid)]})
        payments = payments.exists()
        other = payments.filtered(lambda payment: payment.partner_bank_id.id != named[payment.id])
        other._vinsetra_stamp()
        ((payments & checked) - other)._vinsetra_record()
        return result
