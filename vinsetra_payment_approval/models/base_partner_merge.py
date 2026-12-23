"""The merge of contacts, the bills of the merged supplier and the payments sent to it.

The merge moves everything that names a source contact onto the destination by SQL (base/wizard/base_partner_merge.py,
`_update_foreign_keys`), and no write of a bill or a payment runs. What the module recorded names contacts by their ids: a bill
would read as changed after it was posted and wait for ever, and a payment sent before the merge would be judged again when
Odoo marks it paid. So after the merge the bills that were as judged, those of the contacts under the merged ones too, are
judged again with all the bills of the supplier they have now (account_move.py, `_vinsetra_approval_follow_supplier`): two
contacts for one supplier may each have been under the limit. The payments that were as let go are recorded with the payee
and bank account they name now.
"""

from odoo import models

from .account_payment import RELEASED
from .common import LEFT


class BasePartnerMergeAutomaticWizard(models.TransientModel):
    _inherit = "base.partner.merge.automatic.wizard"

    def _merge(self, partner_ids, dst_partner=None, extra_checks=True):
        partners = self.env["res.partner"].browse(partner_ids)
        bills = self.env["account.move"]._vinsetra_approval_judged_under(partners)
        payments = self.env["account.payment"].sudo().search([
            (RELEASED, "!=", False), *LEFT,
            "|", ("partner_id", "in", partners.ids), ("partner_bank_id.partner_id", "in", partners.ids),
        ])
        payments = payments.filtered(lambda payment: payment[RELEASED] == payment._vinsetra_approval_hold_key())
        result = super()._merge(partner_ids, dst_partner=dst_partner, extra_checks=extra_checks)
        # Odoo empties the cache before each of its SQL passes, not after the last one.
        self.env.invalidate_all()
        self.env["account.move"]._vinsetra_approval_follow_supplier(bills)
        payments.exists()._vinsetra_approval_record()
        return result
