"""The hold: while a bill of a supplier waits for approval, no payment to that supplier leaves draft.

A payment prepared in Vendor Payments names no bill until it is matched, so the hold is on the supplier, not on one bill:
a payment out to the supplier, or to a bank account of the supplier, from a company under the same root as the waiting
bill, is refused while any such bill waits (account_move.py, `_vinsetra_approval_waiting_for`). The waiting bill's own Pay
goes the same way.

The check is a constraint, as in Bank Account Guard (vinsetra_account_bank_guard, models/account_payment.py): every way
a payment leaves draft writes its state (`action_post`, `action_validate`, the wizard Register Payment, a write of the
state, which makes and posts the entry, account/models/account_payment.py, `write`), and Odoo runs the constraint on that
write, and on the recompute of the state from the entry's lines (`_compute_state`). A refusal rolls the whole call back.

The same recompute marks a payment in process paid when it is matched, and back: that sends nothing. Each payment records
what the hold let go, and to whom (`vinsetra_released_to`), and the hold judges again only another payee, bank account,
company or amount.

A payment linked to or matched with a bill goes to the bill's supplier, and with an approved bill to the bank account the
approval was given on (account_move.py, `_vinsetra_approval_check_payments`).

A payment counts as sent while its journal entry is posted too, whatever state the payment itself is put in: the entry can be
posted by its own button, and the payment's state written back to draft (account_move.py, `write`).
"""

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_amount, format_date

from .common import DEFERRED_KEY, JUDGED_TYPES, SENT, STAMP_KEY, STAMPING, Deferred, key_amount, money_lines, stamped

# The fields of a payment whose change runs the hold. The currency follows the journal (account/models/account_payment.py,
# `_compute_currency_id`).
HELD = ("state", "partner_id", "partner_bank_id", "company_id", "payment_type", "move_id", "amount", "currency_id",
        "journal_id")
RELEASED = "vinsetra_released_to"
# What the company owes or is owed.
OWED = ("asset_receivable", "liability_payable")


class AccountPayment(models.Model):
    _inherit = "account.payment"

    vinsetra_released_to = fields.Char(
        string="Released for", readonly=True, copy=False, groups="base.group_user",
        help="The company, payee, bank account and amount the payment approval hold let go. Odoo sets it.")

    def _vinsetra_approval_payees(self):
        """Whom the money goes to: the payee, the holder of the bank account it is sent to, and the partners its lines are
        booked on. A payment can name a bank account of another partner, or no partner at all."""
        self.ensure_one()
        return self.partner_id | self.partner_bank_id.partner_id | self.move_id.line_ids.partner_id

    def _vinsetra_approval_hold_key(self):
        """The payment's amount and what its entry books: either can be changed without the other."""
        self.ensure_one()
        booked = sum(line.balance for line in self.move_id.line_ids if line.balance > 0)
        return "%d,%d,%d,%s in %d,%s" % (
            self.company_id.id, self.partner_id.id, self.partner_bank_id.id,
            key_amount(self.amount, self.currency_id), self.currency_id.id,
            key_amount(booked, self.company_currency_id))

    def _vinsetra_approval_pays_out(self):
        """An outbound payment, or one with a line that debits what the company owes or is owed, or credits an account money
        moves through: `create` takes a payment's own lines (`line_ids`), so an "inbound" payment can take money out. Each
        line is read by itself, in both currencies, for two lines that cancel out would hide from a sum. Odoo's own split of
        the lines (`_seek_for_lines`) is not used: it calls two lines on a cash account of another journal write-off lines."""
        self.ensure_one()
        if self.payment_type == "outbound":
            return True
        lines = self.move_id.line_ids
        owed = lines.filtered(lambda line: line.account_type in OWED)
        if any(line.balance > 0 or line.amount_currency > 0 for line in owed):
            return True
        credited = (lines - owed).filtered(lambda line: line.balance < 0 or line.amount_currency < 0)
        if not credited:
            return False  # an ordinary incoming payment credits only what a customer owes
        return bool(credited.account_id & self._get_valid_liquidity_accounts() or money_lines(credited))

    def _vinsetra_approval_left(self):
        """Sent, or booked as money gone: its entry is posted."""
        self.ensure_one()
        return self.state in SENT or self.move_id.state == "posted"

    def _vinsetra_approval_sent_out(self):
        """A payment that names nobody too: the hold cannot tell whom it pays, but its link to a bill is judged."""
        self.ensure_one()
        return self._vinsetra_approval_left() and self._vinsetra_approval_pays_out()

    def _vinsetra_approval_by_hand(self, vals):
        if RELEASED in vals and not stamped(self.env):
            raise UserError(self.env._("Odoo records whom the payment approval hold let a payment go to; it cannot be "
                                       "set by hand."))

    def _vinsetra_approval_released_key(self):
        """What RELEASED is to hold: what a payment that left draft and takes money out sends, nothing for another."""
        self.ensure_one()
        return self._vinsetra_approval_hold_key() if self._vinsetra_approval_sent_out() else False

    def _vinsetra_approval_record(self):
        for payment in self.sudo():
            key = payment._vinsetra_approval_released_key()
            if (payment.vinsetra_released_to or False) != key:
                payment.with_context(**{STAMP_KEY: STAMPING}).write({RELEASED: key})

    def _vinsetra_approval_deferred(self):
        """Whether an outer create checks these payments at its end."""
        deferred = self.env.context.get(DEFERRED_KEY)
        if not isinstance(deferred, Deferred) or deferred.closed:
            return False
        deferred.update(self.ids)
        return True

    def _vinsetra_approval_stamp(self):
        if self._vinsetra_approval_deferred():
            return
        self._check_vinsetra_supplier_hold()
        self._vinsetra_approval_record()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._vinsetra_approval_by_hand(vals)
        # Set here, so that a default_ key of the caller's context does not fill it.
        vals_list = [dict(vals, **{RELEASED: False}) for vals in vals_list]
        # Register Payment makes the payments of a batch in one create, and Odoo writes the entry and the state of each by
        # itself: they are checked together at the end, so that the message names every held one.
        deferred = Deferred()
        payments = super(AccountPayment, self.with_context(**{DEFERRED_KEY: deferred})).create(vals_list).with_env(self.env)
        deferred.closed = True
        (payments | self.browse(deferred).exists())._vinsetra_approval_stamp()
        return payments

    def write(self, vals):
        self._vinsetra_approval_by_hand(vals)
        if vals.get("state") in SENT and not any(name in vals for name in HELD if name != "state"):
            # Odoo makes the entries of several payments one by one, each with a write of its own
            # (account/models/account_payment.py, `_generate_journal_entry`), so the constraint would name the first held
            # payment only.
            self.sudo().filtered(
                lambda payment: payment.state not in SENT and payment._vinsetra_approval_pays_out())._vinsetra_approval_hold()
        linked = {payment.id: payment.sudo().invoice_ids for payment in self} if "invoice_ids" in vals else None
        result = super().write(vals)
        if any(name in vals for name in HELD):
            self._vinsetra_approval_stamp()
        if linked is not None:
            self._vinsetra_approval_check_links(linked)
        return result

    def _vinsetra_approval_check_links(self, before):
        """The bills newly linked to these payments (`invoice_ids`, the other side of the bill's `matched_payment_ids`): a
        payment the hold let go is not judged again on a write of its links."""
        for payment in self.sudo():
            added = payment.invoice_ids - before.get(payment.id, payment.browse())
            added._vinsetra_approval_check_payments(payment)

    def _vinsetra_approval_label(self):
        """What a refusal calls this payment. A draft has no number, and Odoo names each one "Draft Payment"
        (account/models/account_payment.py, `_compute_display_name`): its amount, date and memo tell it from the others. The
        number a payment gets while it is sent goes with the refusal, so only one that had its number before is named by it."""
        self.ensure_one()
        if self.name and self.create_date != self.env.cr.now():
            return self.name
        label = self.env._("of %(amount)s on %(date)s", amount=format_amount(self.env, self.amount, self.currency_id),
                           date=format_date(self.env, self.date))
        return "%s (%s)" % (label, self.memo) if self.memo else label

    def _vinsetra_approval_hold(self):
        """Refuses these payments out, the held ones all in one message, while a bill owed to a payee waits."""
        Move = self.env["account.move"]
        waiting = {}  # read once for each payee
        refusals = []
        for payment in self:
            bills = Move.sudo()
            for payee in payment._vinsetra_approval_payees():
                asked = (payment.company_id.root_id, payee.commercial_partner_id)
                if asked not in waiting:
                    waiting[asked] = Move._vinsetra_approval_waiting_for(*asked)
                bills |= waiting[asked]
            if not bills:
                continue
            refusal = self.env._(
                "Payment %(payment)s to %(supplier)s is held %(until)s.", payment=payment._vinsetra_approval_label(),
                supplier=payment.partner_id.display_name or bills[0].commercial_partner_id.display_name,
                until=bills._vinsetra_approval_until())
            suppliers = bills._vinsetra_approval_suppliers()
            if payment.partner_id and payment.partner_id.commercial_partner_id not in suppliers:
                refusal += " " + self.env._(
                    "What waits is owed to %(suppliers)s: the payment names a bank account or a journal item of that supplier.",
                    suppliers=", ".join(suppliers.mapped("display_name")))
            refusals.append(refusal)
        if refusals:
            raise ValidationError("\n".join(refusals))

    @api.constrains(*HELD)
    def _check_vinsetra_supplier_hold(self):
        if self._vinsetra_approval_deferred():
            return
        # Every user, the administrator and the superuser included: the rule is on the money, not on a role.
        judged = self.sudo().filtered(
            lambda payment: payment._vinsetra_approval_sent_out()
            and payment.vinsetra_released_to != payment._vinsetra_approval_hold_key())
        for payment in judged:
            matched = payment.move_id.line_ids.matched_credit_ids.credit_move_id.move_id
            bills = payment.invoice_ids | matched.filtered(lambda move: move.move_type in JUDGED_TYPES)
            bills._vinsetra_approval_check_payments(payment)
        judged._vinsetra_approval_hold()
