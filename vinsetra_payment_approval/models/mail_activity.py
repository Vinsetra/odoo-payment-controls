"""The approval requests are the module's own.

Odoo lets anyone who may write or post on a document write, delete and mark done its activities
(mail/models/mail_activity.py, `_check_access`). A request on a bill that waits is therefore kept as the module made it:
nobody but the module creates one, moves it to another person or document, rewords, archives or deletes it; marking it done is
the approval, by the approver only (account_move.py, `_vinsetra_approval_give`). A request on a bill that no longer waits is an
ordinary activity. The module's own writes pass, and so does the uninstall of the module (common.py, `uninstalling`).

The requests only tell the approver. The hold reads the bill, so a request lost (its type deleted while nothing waits)
holds nothing back and lets nothing through.

Odoo deletes the activities of a user it archives (mail/models/res_users.py, `action_archive`), so an approver with waiting
bills is archived after another approver is named: the requests move to that person.
"""

from odoo import api, models
from odoo.exceptions import UserError

from .common import APPROVE_TYPE, stamped, uninstalling

# A write of one of these moves a request to another person, document or type, or makes it say something else than what
# marking it done does.
KEPT = ("user_id", "res_model", "res_model_id", "res_id", "activity_type_id", "summary", "note")


class MailActivity(models.Model):
    _inherit = "mail.activity"

    def _vinsetra_approval_free(self):
        return stamped(self.env) or uninstalling(self.env)

    def _vinsetra_approval_kind(self):
        return self.env.ref(APPROVE_TYPE, raise_if_not_found=False)

    def _vinsetra_approval_live_requests(self):
        """Those of these activities that are requests on a bill that waits for approval."""
        kind = self._vinsetra_approval_kind()
        if not kind:
            return self.browse()
        requests = self.sudo().filtered(
            lambda activity: activity.activity_type_id == kind and activity.res_model == "account.move"
            and activity.res_id)
        bills = self.env["account.move"].sudo().browse(set(requests.mapped("res_id"))).exists()
        waiting = bills._vinsetra_approval_waiting()
        return self.browse(requests.filtered(lambda activity: activity.res_id in waiting.ids).ids)

    def _vinsetra_approval_check_kept(self):
        if self._vinsetra_approval_live_requests():
            raise UserError(self.env._(
                "A payment approval request stays with the approver until the payment is approved. To give the requests to "
                "another person, or to archive the approver, first name another approver in Settings > Invoicing > Vendor "
                "Payments."))

    @api.model_create_multi
    def create(self, vals_list):
        activities = super().create(vals_list)
        kind = self._vinsetra_approval_kind()
        if kind and not self._vinsetra_approval_free() and kind in activities.sudo().activity_type_id:
            raise UserError(self.env._("Odoo asks for payment approvals itself; such a request cannot be made by hand."))
        return activities

    def write(self, vals):
        if not self._vinsetra_approval_free():
            kind = self._vinsetra_approval_kind()
            if kind and vals.get("activity_type_id") == kind.id and any(
                    activity.activity_type_id != kind for activity in self.sudo()):
                raise UserError(self.env._(
                    "Odoo asks for payment approvals itself; such a request cannot be made by hand."))
            if any(name in vals for name in KEPT) or ("active" in vals and not vals["active"]):
                self._vinsetra_approval_check_kept()
        return super().write(vals)

    def unlink(self):
        if not self._vinsetra_approval_free():
            self._vinsetra_approval_check_kept()
        return super().unlink()

    def _action_done(self, feedback=False, attachment_ids=None):
        # Marking a request done approves the payment, as the approver's button does, and is refused to anyone else.
        if not self._vinsetra_approval_free():
            requests = self._vinsetra_approval_live_requests()
            if requests:
                bills = self.env["account.move"].browse(set(requests.sudo().mapped("res_id")))
                bills._vinsetra_approval_give(keep=requests)
        return super()._action_done(feedback=feedback, attachment_ids=attachment_ids)
