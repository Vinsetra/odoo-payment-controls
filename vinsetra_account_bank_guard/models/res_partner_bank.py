"""Two people for a bank account: nobody who entered or changed an account since it was last trusted can trust it.

Odoo lets any user of "Validate bank account" (or Settings) trust an account, the one who has just typed it in included
(account/models/res_partner_bank.py, `_user_can_trust`). A trusted account keeps only its number and partner locked
(`write`, `lock_fields`); this module locks the rest of where the money goes too.

A buyer enters accounts here through an access line of this module, by its group "Supplier records" or as a Purchase
administrator, and not by "Contact / Creation", the group Odoo itself lets write accounts (base/security/
ir.model.access.csv, res_partner_bank lines): a user without "Contact / Creation" may enter or change only the accounts of
outside contacts, and that group lifts the rule (`scope_binds`). An outside contact is no company of this database, and has
no employee and no user of this database among itself and its people.
"""

from odoo import Command, api, fields, models
from odoo.exceptions import UserError

ENTERED_BY = "vinsetra_entered_by_id"
EDITORS = "vinsetra_editor_ids"
# The states of a payment that has left draft and stands for money sent (account/models/account_payment.py, `state`).
SENT = ("in_process", "paid")
# The payments whose money left by the books: sent, or in another state with their journal entry posted all the same.
LEFT = ["|", ("state", "in", SENT), ("move_id.state", "=", "posted")]
# Our context key, set by `write` below while it un-trusts, so that Odoo's own check lets an editor un-trust. Its value is
# an object of this module: a caller's context, which comes as JSON, cannot hold it.
UNTRUST_KEY = "vinsetra_account_bank_guard_untrust"
UNTRUSTING = object()
# Our context key while Odoo copies a contact's new name onto the holder name of its accounts (res_partner.py of this
# module). Its value is a HolderSync, which a caller's context cannot hold either.
HOLDER_SYNC = "vinsetra_account_bank_guard_holder_sync"


class HolderSync:
    """The new name of a contact, while Odoo copies it onto the accounts that bore the old one."""

    def __init__(self, name):
        self.name = name


def two_people_binds(env):
    """False for code in superuser mode and for Settings administrators, who can give themselves any right anyway."""
    return not env.su and not env.user.has_group("base.group_system")


def company_partners(env):
    """The contacts of the companies of this database themselves, archived companies included: not the contacts under
    them, for anyone who may write contacts can move one out (`parent_id`)."""
    return env["res.company"].sudo().with_context(active_test=False).search([]).partner_id


def own_company_partners(env):
    """The commercial partners of the companies of this database, archived ones included."""
    return company_partners(env).commercial_partner_id


def inside_reason(env, partner):
    """Why `partner`, a commercial partner, is not an outside contact, in words for a refusal; None for an outside one."""
    if partner in own_company_partners(env):
        return env._("%(partner)s is a company of this database.", partner=partner.display_name)
    if "hr.employee" in env and env["hr.employee"].sudo().with_context(active_test=False).search_count(
            [("work_contact_id", "child_of", partner.id)], limit=1):
        return env._("%(partner)s, or a contact under it, is an employee.", partner=partner.display_name)
    if env["res.users"].sudo().with_context(active_test=False).search_count(
            [("partner_id", "child_of", partner.id)], limit=1):
        return env._("%(partner)s, or a contact under it, is a user of this database.", partner=partner.display_name)
    return None


def scope_binds(env):
    """Only users without "Contact / Creation" are kept to outside contacts; superuser code is not."""
    return not env.su and not env.user.has_group("base.group_partner_manager")


class ResPartnerBank(models.Model):
    _inherit = "res.partner.bank"

    vinsetra_entered_by_id = fields.Many2one(
        "res.users", string="Entered by", readonly=True, copy=False, tracking=True, index="btree_not_null",
        help="The person who entered this account or last changed its number, holder, bank, clearing number or payment codes.",
    )
    vinsetra_editor_ids = fields.Many2many(
        "res.users", "vinsetra_bank_guard_editor_rel", "bank_id", "user_id", string="Changed since trusted by",
        readonly=True, copy=False,
        help="Everybody who entered this account or changed its number, holder, bank, clearing number or payment codes since "
             "it was last trusted. None of them can trust it: another person must.",
    )

    # ---- where the money goes

    @api.model
    def _vinsetra_routing_fields(self):
        """The fields of an account the bank reads, from the account itself, from a payment file or from the QR code Odoo
        shows on a payment to a trusted account (account/models/account_payment.py, `_compute_qr_code`). The clearing number
        is the US routing number too. The last ones come with Odoo's country modules and are read there in place of the
        number: `proxy_value` with account_qr_code_emv (Singapore, Hong Kong, Thailand, Brazil, Vietnam, Cambodia),
        `l10n_ch_qr_iban` with l10n_ch. Left out: the merchant code and key of l10n_id, which only an administrator reads and
        writes (`groups`). A module that adds such a field extends this method."""
        names = ("acc_number", "sanitized_acc_number", "clearing_number", "acc_holder_name", "bank_id", "bank_name", "bank_bic",
                 "proxy_type", "proxy_value", "l10n_kh_merchant_id", "l10n_ch_qr_iban", "l10n_mx_edi_clabe", "aba_bsb")
        return tuple(name for name in names if name in self._fields)

    @api.model
    def _vinsetra_identity_fields(self):
        """The fields that say where the money goes: who changes one joins the editors of the account. The partner is one the
        bank does not read; the merge of contacts moves accounts and payments together."""
        return ("partner_id", *self._vinsetra_routing_fields())

    @api.model
    def _vinsetra_locked_fields(self):
        """Locked on a trusted account beyond Odoo's own lock (acc_number, sanitized_acc_number, partner_id, acc_type)."""
        return tuple(name for name in self._vinsetra_routing_fields() if name not in ("acc_number", "sanitized_acc_number"))

    # ---- who changed it

    def _vinsetra_changed(self, vals, names):
        """The accounts of self on which `vals` changes one of `names`, compared the way Odoo compares its own lock."""
        names = [name for name in names if name in vals]

        def differs(account, name):
            field = account._fields[name]
            return account[name] != field.convert_to_record(field.convert_to_cache(vals[name], account), account)

        return self.filtered(lambda account: any(differs(account, name) for name in names)) if names else self.browse()

    def _vinsetra_editors(self):
        """Who will have changed this account since it was last trusted once the record or the form in progress is saved."""
        self.ensure_one()
        origin = self._origin
        if not origin:
            return self.env.user  # a new account: whoever saves it enters it
        editors = origin.sudo().vinsetra_editor_ids.with_env(self.env)
        for name in self._vinsetra_identity_fields():
            value = self[name]
            if isinstance(value, models.BaseModel):
                value = value._origin
            if value != origin[name]:
                return editors | self.env.user  # the form changes where the money goes
        return editors

    def _vinsetra_own_company(self):
        """An account of a company of this database receives money; trusting it is left to Odoo's own right, so that a new
        bank journal does not stop the company's invoices (account/models/account_move.py, `_post`, the check of the
        company's bank account) where nobody else holds the right. The company's own contact only, as a bank journal's
        account must be (account/models/account_journal.py, `write`, "mismatch"): a contact under it can be moved out and
        paid as a supplier."""
        self.ensure_one()
        return self.sudo().partner_id in company_partners(self.env)

    def _user_can_trust(self):
        # EXTENDS account: Odoo asks this before it trusts on create (account/models/res_partner_bank.py, `create`), for a bank
        # journal's own account (account/models/account_journal.py, `create` and `write`), before `write` and for the form's
        # toggle (`_compute_user_has_group_validate_bank_account`). Only the trusting of an untrusted account is limited, so an
        # editor may still un-trust; `write` below refuses an editor's trust with its own message before Odoo asks.
        if self.env.su and self.env.context.get(UNTRUST_KEY) is UNTRUSTING:
            return True  # the module's own un-trusting; Odoo refuses it to OdooBot, outside of tests
        if not super()._user_can_trust():
            return False
        if self.env.context.get(UNTRUST_KEY) is UNTRUSTING or self.allow_out_payment or not two_people_binds(self.env):
            return True
        if self._vinsetra_own_company():
            return True
        return self.env.user not in self._vinsetra_editors()

    @api.depends(lambda self: (*self._vinsetra_identity_fields(), "allow_out_payment", EDITORS))
    @api.depends_context("uid")
    def _compute_user_has_group_validate_bank_account(self):
        # EXTENDS account: the same value, recomputed in the form when a field of the account's identity changes.
        super()._compute_user_has_group_validate_bank_account()

    # ---- whose accounts a user without "Contact / Creation" may touch

    def _vinsetra_check_scope(self, partners=None):
        """Refuses the accounts of self, or the accounts to be made for `partners`."""
        if not scope_binds(self.env):
            return
        for partner in (self.sudo().partner_id if partners is None else partners.sudo()).commercial_partner_id:
            reason = inside_reason(self.env, partner)
            if reason:
                raise UserError(self.env._(
                    "You may enter or change only the bank accounts of outside contacts: %(reason)s A person with the right "
                    "'Contact / Creation' can do it.", reason=reason))

    # ---- a payment that left draft

    def _vinsetra_sent_payments(self):
        """The payments in process or paid that take money out to an account of self, as superuser, and those the guard let
        through to it as such: the draft entry of a payment sent with its own lines can be turned round, the account given
        another number, and the entry turned back (account_payment.py, SENT_TO, names the account and not its number)."""
        payments = self.env["account.payment"].sudo().search(
            [("partner_bank_id", "in", self.ids), *LEFT], order="payment_type desc, id desc")
        recorded = payments.filtered("vinsetra_sent_to")
        return payments & (recorded | (payments - recorded)._vinsetra_money_out())

    def _vinsetra_paid_to(self):
        """The accounts of self that such a payment names."""
        return self & self.browse(self._vinsetra_sent_payments().partner_bank_id.ids)

    def _vinsetra_check_sent_payments(self):
        """Refuses a change of what the bank reads on an account that a payment sends money to, or has sent it to: whoever
        sends a payment at the bank reads the account from it, and in Community Register Payment marks a payment paid at
        once, before anybody has sent it. A paid payment keeps the account it went to."""
        sent = self._vinsetra_sent_payments()[:1]
        if sent:
            raise UserError(self.env._(
                "Payment %(payment)s sends money to the bank account %(account)s, or has sent it: enter the new details "
                "as a new bank account, so that the payment keeps the account it names, and let another person trust it. "
                "If the number stays the same, first switch Send Money off on this account and choose another contact as its "
                "Account Holder, for Odoo keeps one account of a number per contact.",
                payment=sent.display_name, account=sent.partner_bank_id.acc_number,
            ))

    # ---- create and write

    def _vinsetra_by_hand(self, vals):
        if (ENTERED_BY in vals or EDITORS in vals) and not self.env.su:
            raise UserError(self.env._("Odoo records who entered or changed a bank account; it cannot be set by hand."))

    def _vinsetra_holder_follows(self, vals):
        """Whether the holder name in a write of the partner is only the one Odoo computes from the partner
        (base/models/res_bank.py, `_compute_account_holder_name`): it is not in `vals`, or the form filled it in and sent it
        with the partner."""
        if "acc_holder_name" not in vals:
            return True
        partner = self._fields["partner_id"].convert_to_cache(vals["partner_id"], self)
        return vals["acc_holder_name"] == self.env["res.partner"].sudo().browse(partner or ()).name

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._vinsetra_by_hand(vals)
            # Set here, so a default_ key of the caller's context cannot name somebody else.
            vals.setdefault(ENTERED_BY, self.env.uid)
            vals.setdefault(EDITORS, [Command.set([self.env.uid])])
        # Before the account is written: Odoo's import of an electronic invoice catches the refusal, notes it on the bill and
        # goes on (account_edi_ubl_cii/models/account_edi_common.py, `_import_partner_bank`).
        self.browse().check_access("create")  # whoever has no right at all gets Odoo's own refusal, which names nobody
        holder = self._fields["partner_id"]
        self._vinsetra_check_scope(self.env["res.partner"].browse(
            {holder.convert_to_cache(vals.get("partner_id"), self) for vals in vals_list} - {None}))
        accounts = super().create(vals_list)
        accounts._vinsetra_check_scope()  # a default_ key of the caller's context can name the partner too
        return accounts

    def write(self, vals):
        sync = self.env.context.get(HOLDER_SYNC)
        if isinstance(sync, HolderSync) and self.env.su and set(vals) == {"acc_holder_name"} \
                and vals["acc_holder_name"] == sync.name:
            # Odoo copies a contact's new name, as superuser, onto the holder name of its accounts that bore the old one
            # (base/models/res_partner.py, `write`). A trusted account, and one a payment sent money to, keep the name
            # their bank holds: as a change of where the money goes it would un-trust the one and refuse the rename for
            # the other. The rest follow, and the renamer joins their people. The accounts of a company of this database
            # follow it as in Odoo: customers pay to them, and the QR code of an invoice shows the holder.
            own = self.filtered(lambda account: account._vinsetra_own_company())
            if own:
                super(ResPartnerBank, own).write(vals)
            follow = self - own - self.filtered("allow_out_payment") - self._vinsetra_paid_to()
            return follow.with_context(**{HOLDER_SYNC: None}).write(vals) if follow else True
        if "partner_id" in vals and self._vinsetra_holder_follows(vals):
            # The account of a payment that sent money keeps the holder name the bank reads, written with the partner so
            # that Odoo does not compute it again.
            keep = self._vinsetra_changed(vals, ("partner_id",)).filtered(
                lambda account: account.acc_holder_name != vals.get("acc_holder_name"))._vinsetra_paid_to()
            if keep:
                for account in keep:
                    account.write(dict(vals, acc_holder_name=account.acc_holder_name))
                rest = self - keep
                return rest.write(vals) if rest else True
        self._vinsetra_by_hand(vals)
        self.check_access("write")
        self._vinsetra_check_scope()
        if vals.get("active") and "allow_out_payment" not in vals:
            # Odoo's Delete archives an account with its trust, and asks whoever enters its number again to unarchive it
            # (account/models/res_partner_bank.py, `create`): a deleted account comes back untrusted. The company's own
            # accounts follow Odoo.
            self.filtered(
                lambda account: not account.active and account.allow_out_payment and not account._vinsetra_own_company()
            ).sudo().write({"allow_out_payment": False})
        untrusting = "allow_out_payment" in vals and not vals["allow_out_payment"]
        trusting = bool(vals.get("allow_out_payment"))
        if not self.env.su and not untrusting:
            locked = self.filtered("lock_trust_fields")._vinsetra_changed(vals, self._vinsetra_locked_fields())
            if locked:
                raise UserError(self.env._(
                    "The bank account %(account)s is trusted: un-trust it before you change its holder, bank, clearing "
                    "number or payment codes.", account=locked[0].acc_number,
                ))
        entering = self._vinsetra_changed(vals, self._vinsetra_identity_fields())
        self._vinsetra_changed(vals, self._vinsetra_routing_fields())._vinsetra_check_sent_payments()
        # A user without the right to trust gets Odoo's own refusal, which says so; this one is for those who have it.
        if trusting and two_people_binds(self.env) and self.env.user.has_group("account.group_validate_bank_account"):
            # An account of the company's own contact follows Odoo's right only if it stays there: one moved to
            # another contact in the same write is that contact's account.
            stays_own = "partner_id" not in vals or self.env["res.partner"].sudo().browse(vals["partner_id"] or []) \
                in company_partners(self.env)
            for account in self:
                if (account.allow_out_payment and account not in entering) \
                        or (stays_own and account._vinsetra_own_company()):
                    continue
                if account in entering or self.env.user in account.sudo().vinsetra_editor_ids:
                    raise UserError(self.env._(
                        "You entered or changed the bank account %(account)s since it was last trusted, so another "
                        "person must trust it.", account=vals.get("acc_number") or account.acc_number,
                    ))
        # Superuser code that changes where a trusted account sends the money (the merge of two contacts, for one) takes its
        # trust away, so a person other than the changer must trust it again.
        moved = entering.filtered("allow_out_payment") if self.env.su and not untrusting and not trusting else self.browse()
        records = self.with_context(**{UNTRUST_KEY: UNTRUSTING}) if untrusting or moved else self
        rest = records - entering
        if rest:
            super(ResPartnerBank, rest).write(dict(vals, **{EDITORS: [Command.clear()]}) if trusting else vals)
        if entering:
            # People named in `vals` come from superuser code only, as `_vinsetra_by_hand` checked: they stand.
            changed = {ENTERED_BY: self.env.uid, EDITORS: [Command.clear()] if trusting else [Command.link(self.env.uid)],
                       **vals}
            if records & entering & moved:
                super(ResPartnerBank, records & entering & moved).write(dict(changed, allow_out_payment=False))
            if (records & entering) - moved:
                super(ResPartnerBank, (records & entering) - moved).write(changed)
        self._vinsetra_check_scope()
        return True
