"""The journal entry of a payment, posted, set back to draft or deleted by itself.

A payment out whose entry is posted is booked as money gone, whatever its own state (account_payment.py, `_vinsetra_left`), so
the guard judges it when its entry is posted and forgets its recipient when neither stands any more.
"""

from odoo import models

from .res_partner_bank import SENT


class AccountMove(models.Model):
    _inherit = "account.move"

    def write(self, vals):
        result = super().write(vals)
        if "state" in vals:
            payments = self.sudo().payment_ids
            if vals["state"] == "posted":
                payments._vinsetra_stamp()
            else:
                payments._vinsetra_record()
        return result

    def unlink(self):
        # An entry can be deleted while its payment stays: the database then empties the payment's `move_id` with no write of
        # the payment. Only a payment that is not sent itself left draft by its entry alone. A sent one is not read after its
        # entry is gone: Odoo deletes the entry first when the payment is deleted (account/models/account_payment.py,
        # `unlink`), and refuses a sent payment without an entry as soon as its state is computed again (`_check_move_id`).
        payments = self.sudo().payment_ids.filtered(lambda payment: payment.state not in SENT)
        result = super().unlink()
        payments.exists()._vinsetra_record()
        return result
