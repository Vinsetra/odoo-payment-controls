"""A contact that moves to another company takes its bills to another supplier.

The commercial entity of a contact, by which the module adds up and holds, follows its company. Odoo then moves to the new
entity the lines that carry the contact itself (account/models/partner.py, `write`), not those of the contacts under it. So the
open bills of the moved contacts and of those under them that were as judged are judged again with all the bills of the
supplier they have now, and whoever moved the contact approves none of its bills (account_move.py,
`_vinsetra_approval_follow_supplier`). The open bills of the company they join are judged again too, where their sum has grown.

A contact moves by its own `parent_id`, by "Is a Company" (`is_company`), which makes it a company of its own under the same
parent, or by the `child_ids` of a company, in a write or in the create of a new contact. There Odoo writes each child's
`parent_id` through this `write` too, but as the user of the request (odoo/orm/fields_relational.py, One2many `write_real`,
`_check_sudo_commands`), not as the user this write is made for (`with_user`), so the commands are read here as well. The entity
itself (`commercial_partner_id`) is a stored computed field, which the ORM takes in a write like any other.
"""

from odoo import Command, api, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    def _vinsetra_approval_moved(self, vals):
        """The contacts whose company `vals` may change, as they are before the write."""
        moved = self.browse()
        if "parent_id" in vals:
            # As Odoo stores it: a number with a fraction, which JSON can carry, is no contact to it.
            parent = self._fields["parent_id"].convert_to_cache(vals["parent_id"], self) or False
            moved |= self.filtered(lambda partner: partner.sudo().parent_id.id != parent)
        if "is_company" in vals:
            moved |= self.filtered(lambda partner: partner.sudo().is_company != bool(vals["is_company"]))
        if "commercial_partner_id" in vals:
            moved |= self
        for command in vals.get("child_ids") or ():
            if command[0] in (Command.UNLINK, Command.LINK):
                moved |= self.browse(command[1])
            elif command[0] in (Command.CLEAR, Command.SET):
                moved |= self.sudo().child_ids.with_env(self.env)
                if command[0] == Command.SET:
                    moved |= self.browse(command[2])
        return moved

    def _vinsetra_approval_joined(self, vals, moved):
        """The companies that contacts moved by `vals` may join. An entity written by itself is taken as it is: the contact it
        names can have another one."""
        def named(name):
            return self.browse(vals.get(name) and self._fields[name].convert_to_cache(vals[name], self) or ())

        joined = named("parent_id")
        if vals.get("child_ids"):
            joined |= self
        if "is_company" in vals:
            joined |= moved.sudo().parent_id.with_env(self.env)
        return joined.sudo().exists().commercial_partner_id | named("commercial_partner_id").sudo().exists()

    def _vinsetra_approval_bills_moved_by(self, vals):
        Move = self.env["account.move"]
        moved = self._vinsetra_approval_moved(vals)
        if not moved:
            return {}
        bills = Move._vinsetra_approval_judged_under(moved)
        # A contact with no bill, as most are, changes no sum of the company it joins.
        if Move._vinsetra_approval_owed_to(Move._vinsetra_approval_contacts([("id", "child_of", moved.ids)]), []):
            bills |= Move._vinsetra_approval_judged_under(self._vinsetra_approval_joined(vals, moved))
        return bills

    @api.model_create_multi
    def create(self, vals_list):
        bills = {}
        for vals in vals_list:
            if vals.get("child_ids"):
                # A new contact moves nobody by its own `parent_id`; its list of contacts may take them from their company.
                bills |= self.browse()._vinsetra_approval_bills_moved_by(
                    {name: vals[name] for name in ("child_ids", "parent_id") if name in vals})
        partners = super().create(vals_list)
        self.env["account.move"]._vinsetra_approval_follow_supplier(bills)
        return partners

    def write(self, vals):
        bills = self._vinsetra_approval_bills_moved_by(vals)
        result = super().write(vals)
        self.env["account.move"]._vinsetra_approval_follow_supplier(bills)
        return result
