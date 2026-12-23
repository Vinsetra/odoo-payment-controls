"""Contacts: who may move one between companies, and the holder name of its accounts when it is renamed.

A user without "Contact / Creation" may enter or change only the bank accounts of outside contacts
(models/res_partner_bank.py, `_vinsetra_check_scope`), and that test reads the contact's company and its people when the
account is written. A buyer may write contacts (this module's group "Supplier records"; a Purchase
administrator by purchase/security/ir.model.access.csv, res.partner), and Odoo guards only the contacts of internal users
(base/models/res_partner.py, `write`, `_is_internal`): the contact of a customer's portal user could be taken out of the
customer, the customer's account entered, and the contact put back. So such a user moves no contact whose company is not an
outside contact, out of it or anywhere else. A user who may write contacts and no bank account at all is left alone.

A contact moves by its own `parent_id`, by "Is a Company" (`is_company`), which makes it a company of its own under the same
parent, or by the `child_ids` of a company, in a write or in the create of a new contact: there Odoo writes each child's
`parent_id` at the level of the field, not through this `write` (odoo/orm/fields_relational.py, One2many `write_real`,
`lines[inverse] = ...`; odoo/orm/fields.py, `__set__`, records protected while their company is written), so the commands are
read here.

The scope reads the commercial entity of the account's contact, a stored field that Odoo computes from `parent_id` and
`is_company` (base/models/res_partner.py, `commercial_partner_id`, `_compute_commercial_partner`); the ORM takes it in a
create or a write like any other field, so such a user may not give it. The people of a company are found by `child_of`,
which walks `parent_id`: res.partner keeps no `parent_path` (no `_parent_store`).
"""

from odoo import Command, api, models
from odoo.exceptions import UserError

from .res_partner_bank import HOLDER_SYNC, HolderSync, inside_reason, scope_binds


class ResPartner(models.Model):
    _inherit = "res.partner"

    def _vinsetra_moved(self, vals):
        """The contacts whose company `vals` may change, as they are before the write."""
        moved = self.browse()
        if "parent_id" in vals:
            # As Odoo stores it: a number with a fraction, which JSON can carry, is no contact to it.
            parent = self._fields["parent_id"].convert_to_cache(vals["parent_id"], self) or False
            moved |= self.filtered(lambda partner: partner.sudo().parent_id.id != parent)
        if "is_company" in vals:
            moved |= self.filtered(lambda partner: partner.sudo().is_company != bool(vals["is_company"]))
        for command in vals.get("child_ids") or ():
            if command[0] in (Command.UNLINK, Command.LINK):
                moved |= self.browse(command[1])
            elif command[0] in (Command.CLEAR, Command.SET):
                moved |= self.sudo().child_ids.with_env(self.env)
                if command[0] == Command.SET:
                    moved |= self.browse(command[2])
        return moved

    def _vinsetra_check_moves(self, vals):
        """For a user without "Contact / Creation": no commercial entity given, and no contact moved whose company, before
        the move, is not an outside contact. Moving one into such a company gives that user nothing: its accounts stay
        out of their reach."""
        if not scope_binds(self.env) or not self.env["res.partner.bank"].has_access("write"):
            return
        if "commercial_partner_id" in vals:
            raise UserError(self.env._(
                "Odoo sets a contact's commercial entity itself, from its company: set the company instead."))
        for partner in self._vinsetra_moved(vals).sudo():
            reason = inside_reason(self.env, partner.commercial_partner_id)
            if reason:
                raise UserError(self.env._(
                    "You may move only outside contacts from one company to another: %(reason)s", reason=reason))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            # A new contact moves nobody by its own `parent_id`; its list of contacts may take them from their company.
            moves = {key: vals[key] for key in ("child_ids", "commercial_partner_id") if key in vals}
            self.browse()._vinsetra_check_moves(moves)
        return super().create(vals_list)

    def write(self, vals):
        self._vinsetra_check_moves(vals)
        if vals.get("name"):
            # Odoo copies the new name onto the holder name of the accounts that bore the old one, in superuser mode
            # (base/models/res_partner.py, `write`); models/res_partner_bank.py tells that copy by this key.
            self = self.with_context(**{HOLDER_SYNC: HolderSync(vals["name"])})
        return super(ResPartner, self).write(vals)
