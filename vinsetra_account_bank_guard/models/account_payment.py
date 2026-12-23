"""The payment guard: a payment that takes money out of a bank goes to the payee's own trusted account.

Odoo refuses a payment to an untrusted account only for a payment method that `_get_method_codes_needing_bank_account`
names, and in Community that list is empty (account/models/account_payment.py, `_get_method_codes_needing_bank_account`
returns [], read by `action_post`), so a Manual payment posts to any account.

The check is a constraint, not a wrapper of `action_post`: every way a payment leaves draft writes its state, and the
constraint runs on that write whoever writes it. `action_post` and `action_validate` assign the state, the wizard Register
Payment creates payments and calls `action_post`, and `write` with the state in_process or paid makes and posts the journal
entry before it writes (account/models/account_payment.py, `write`).
A constraint raised there rolls the whole call back, the entry included.

Money out is read from the entry, not only from the payment's type and journal: `create` takes the payment's own lines
(`line_ids`, account/models/account_payment.py, `create`, "Hack to add a custom line") and writes the state with them, so an
"inbound" payment can credit the bank, and a cash journal's payment can credit a bank journal's account. Its entry stays in
draft, and its lines can change later; the payment's state is recomputed from them (`_compute_state` depends on
`move_id.line_ids.amount_residual`), and Odoo runs this constraint on that recompute. Each line is read by itself, in both
currencies: two lines that cancel out, or a line in another currency with no balance, would hide from a sum.

What belongs to a cash journal is read from the journal, never from the payment: a payment's `outstanding_account_id` and
`payment_method_line_id` can name the bank's account, and Odoo counts both among the payment's own accounts
(`_get_valid_liquidity_accounts`). Only a journal of the type Cash or Credit Card has money of its own: a payment of any other
journal (Miscellaneous, by a payment method without a journal) counts as a bank's. The banks of the whole company tree count,
for a payment of the parent company can credit an account of a branch's bank.

A new Community database names no account on its payment methods, and Odoo books the payments of every journal on the company's
Outstanding Receipts and Outstanding Payments (`_get_outstanding_account`). For a payment of a bank journal they count as the
bank's. A cash payment books on them too and stays unchecked, for its entry looks the same as any other cash payment's.

The same recompute marks a payment in process paid when its entry is matched, and back (`_compute_state`, "in_process -->
paid"): that sends nothing, so a payment does not answer for what its account became after it left draft. Each payment
records the recipient the guard let through when it left draft or when its account or payee last changed (`SENT_TO`), and
the guard judges again only another recipient; the record is forgotten when the payment goes back to draft. While it stands,
the account keeps what the bank reads (res_partner_bank.py, `_vinsetra_sent_payments`), whatever the lines have become.

A payment counts as sent while its journal entry is posted too, whatever state the payment itself is in (`_vinsetra_left`):
the entry of a draft payment has a Post button of its own, and the state of a sent payment can be written back to draft or to
canceled while its entry stays posted (account_move.py).

Out of scope: an entry typed by hand in a bank journal and a bank statement line, which are no payments, and a journal
set up by a person with the right Accounting / Administrator (a cash journal over the bank's account). See the README.
"""

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_amount, format_date

from .res_partner_bank import SENT, company_partners

# The fields of a payment whose change runs the guard.
# With another company Odoo offers other accounts of the payee and may put one in place of the payment's own
# (account/models/account_payment.py, `_compute_available_partner_bank_ids`, `_compute_partner_bank_id`).
CHECKED = ("state", "partner_bank_id", "partner_id", "journal_id", "payment_type", "move_id", "outstanding_account_id",
           "company_id")
# A change of these sends more or less money, or other money, to the same recipient. The currency follows the journal
# (account/models/account_payment.py, `_compute_currency_id`).
MONEY = ("amount", "currency_id")
MONEY_SOURCES = (*MONEY, "journal_id")
# The types of the journals whose money is not in a bank.
NO_BANK = ("cash", "credit")
# What the company owes or is owed.
OWED = ("asset_receivable", "liability_payable")
# "account id,payee id" of the recipient the guard let through. Text, not a link: the merge of contacts rewrites every link to
# a merged contact or account by SQL (base/wizard/base_partner_merge.py, `_update_foreign_keys_generic`), and would carry it
# along with the payment's own.
SENT_TO = "vinsetra_sent_to"
# Our context key while the module writes SENT_TO; its value is an object of this module, which a caller's context, sent as
# JSON, cannot hold.
STAMP_KEY = "vinsetra_account_bank_guard_stamp"
STAMPING = object()
# Our context key while `create` makes payments: the ids of those it checks together at its end.
DEFERRED_KEY = "vinsetra_account_bank_guard_deferred"


class Deferred(set):
    """The ids of the payments an outer create checks at its end; a caller's context cannot hold one. After that end it is
    closed: the context lives on in what Odoo runs later, as the messages on tracked fields at the end of the call."""
    closed = False


class AccountPayment(models.Model):
    _inherit = "account.payment"

    vinsetra_sent_to = fields.Char(
        string="Recipient checked when sent", readonly=True, copy=False,
        help="The bank account and payee Bank Account Guard let through when the payment left draft. Odoo sets it.")

    def _vinsetra_left(self):
        """Sent, or booked as money gone: its entry is posted."""
        self.ensure_one()
        return self.state in SENT or self.sudo().move_id.state == "posted"

    def _vinsetra_recipient(self):
        self.ensure_one()
        return "%d,%d" % (self.partner_bank_id.id or 0, self.partner_id.id or 0)

    def _vinsetra_by_hand(self, vals):
        if SENT_TO in vals and self.env.context.get(STAMP_KEY) is not STAMPING:
            raise UserError(self.env._("Odoo records the recipient a payment was sent to; it cannot be set by hand."))

    def _vinsetra_keys(self):
        """What SENT_TO is to hold for each payment of self, by its id: the recipient of a payment that left draft and takes
        money out, nothing for another."""
        out = set(self.filtered(lambda payment: payment._vinsetra_left())._vinsetra_money_out().ids)
        return {payment.id: payment._vinsetra_recipient() if payment.id in out else False for payment in self}

    def _vinsetra_record(self):
        """Records on each payment the recipient it names now, or forgets it (`_vinsetra_keys`). It checks nothing: callers
        check first."""
        payments = self.sudo()
        keys = payments._vinsetra_keys()
        for payment in payments:
            if (payment.vinsetra_sent_to or False) != keys[payment.id]:
                payment.with_context(**{STAMP_KEY: STAMPING}).write({SENT_TO: keys[payment.id]})

    def _vinsetra_deferred(self):
        """Whether an outer create checks these payments at its end."""
        deferred = self.env.context.get(DEFERRED_KEY)
        if not isinstance(deferred, Deferred) or deferred.closed:
            return False
        deferred.update(self.ids)
        return True

    def _vinsetra_stamp(self):
        if self._vinsetra_deferred():
            return
        self._check_vinsetra_recipient_account()
        self._vinsetra_record()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._vinsetra_by_hand(vals)
        # Set here, so that a default_ key of the caller's context does not fill it; on copies, for the caller may make a
        # second payment from the same values.
        vals_list = [dict(vals, **{SENT_TO: False}) for vals in vals_list]
        # Register Payment makes the payments of a batch in one create, and Odoo writes the entry and the state of each by
        # itself: they are checked together at the end, so that the message names every refused one.
        deferred = Deferred()
        payments = super(AccountPayment, self.with_context(**{DEFERRED_KEY: deferred})).create(vals_list).with_env(self.env)
        deferred.closed = True
        (payments | self.browse(deferred).exists())._vinsetra_stamp()
        return payments

    def write(self, vals):
        self._vinsetra_by_hand(vals)
        if vals.get("state") in SENT and not any(name in vals for name in CHECKED if name != "state"):
            # Odoo makes the entries of several payments one by one, each with a write of its own
            # (account/models/account_payment.py, `_generate_journal_entry`), so the constraint would name the first refused
            # payment only.
            self._vinsetra_check_recipients()
        money = {}
        if any(name in vals for name in MONEY_SOURCES):
            money = {payment: [payment[name] for name in MONEY] for payment in self.sudo() if payment._vinsetra_left()}
        result = super().write(vals)
        if any(name in vals for name in CHECKED):
            self._vinsetra_stamp()
        # Another amount is another payment: the recipient let through before is judged as it is now.
        self.sudo().browse([payment.id for payment, before in money.items()
                            if [payment[name] for name in MONEY] != before])._vinsetra_check_recipients(again=True)
        return result

    def _vinsetra_shared_accounts(self):
        """The company's Outstanding Receipts and Outstanding Payments, on which Odoo books the payments of every journal
        whose payment method names no account; empty when the company has none."""
        accounts = self.env["account.account"]
        for payment_type in ("inbound", "outbound"):
            try:
                accounts |= self._get_outstanding_account(payment_type)
            except UserError:
                continue
        return accounts

    def _vinsetra_money_out(self):
        """The payments of self that take money out of a bank: an outbound payment of a bank's journal, one with a line that
        credits an account of the company's banks, or one of a bank's journal with a line that debits what the company owes
        or is owed. Money in does the opposite, whatever it is booked on."""
        def methods(journals):
            return (journals.inbound_payment_method_line_ids | journals.outbound_payment_method_line_ids).payment_account_id

        Journal = self.env["account.journal"].sudo().with_context(active_test=False)
        accounts_of = {}  # read once for a company, not for each payment
        out = []
        for payment in self:
            in_bank = payment.journal_id.type not in NO_BANK
            if in_bank and payment.payment_type == "outbound":
                out.append(payment.id)
                continue
            lines = payment.move_id.line_ids
            owed = lines.filtered(lambda line: line.account_type in OWED)
            if in_bank and any(line.balance > 0 or line.amount_currency > 0 for line in owed):
                out.append(payment.id)
                continue
            credited = (lines - owed).filtered(lambda line: line.balance < 0 or line.amount_currency < 0)
            if not credited:
                continue  # an ordinary incoming payment credits only what a customer owes
            company = payment.company_id
            if company not in accounts_of:
                journals = Journal.search([("company_id", "child_of", company.root_id.id), ("type", "=", "bank")])
                # Where the banks hold the money: each bank journal's own account and its payment methods' outstanding ones.
                accounts_of[company] = (journals.default_account_id, methods(journals), payment._vinsetra_shared_accounts())
            own, outstanding, shared = accounts_of[company]
            banks = own | outstanding
            if in_bank:
                banks |= payment._get_valid_liquidity_accounts() | shared
                credited_own = credited & payment._seek_for_lines()[0]
            else:
                # A cash or credit card journal's own accounts are its own business: an outstanding account it shares with a
                # bank journal, by its payment methods or because they name none, and the bank's account itself only when a
                # person with the right Accounting / Administrator made it the journal's own.
                banks -= payment.journal_id.default_account_id | ((methods(payment.journal_id) | shared) - own)
                credited_own = credited.browse()
            if credited_own or credited.account_id & banks:
                out.append(payment.id)
        return self.browse(out)

    def _vinsetra_label(self):
        """What a refusal calls this payment. A draft has no number, and Odoo names each one "Draft Payment"
        (account/models/account_payment.py, `_compute_display_name`): its amount, date and memo tell it from the others. The
        number a payment gets while it is sent goes with the refusal, so only one that had its number before is named by it."""
        self.ensure_one()
        if self.name and self.create_date != self.env.cr.now():
            return self.name
        label = self.env._("of %(amount)s on %(date)s", amount=format_amount(self.env, self.amount, self.currency_id),
                           date=format_date(self.env, self.date))
        return "%s (%s)" % (label, self.memo) if self.memo else label

    def _vinsetra_refusal(self):
        """Why the money of this payment may not go to the recipient it names, or None."""
        self.ensure_one()
        account = self.partner_bank_id
        payee = self.partner_id
        label = self._vinsetra_label()
        if not account:
            # One company of this database paying another: the companies' own bank details are set up by an accounting
            # administrator, not typed per payment. The other company's own contact only: a contact under it can be moved
            # out (`parent_id`), and a payment to the company that pays names nobody the money goes to; that company is the
            # journal's too, for a payment of a company's journal may belong to its branch.
            if payee and payee in company_partners(self.env) - (self.company_id | self.journal_id.company_id).partner_id:
                return None
            if not payee:
                return self.env._(
                    "Payment %(payment)s names no payee: choose whom the money goes to and the bank account. For money moved "
                    "to your own cash box, card or other account, choose your own company.", payment=label)
            return self.env._(
                "Payment %(payment)s: choose the bank account of %(payee)s to send the money to. If it has none, enter one "
                "first.",
                payment=label, payee=payee.display_name,
            )
        # The payee itself, as Odoo offers it (account/models/account_payment.py, `_compute_available_partner_bank_ids`:
        # `pay.partner_id.bank_ids`); one company over both contacts is not enough, for a contact can be moved under
        # another company (`parent_id`) by anyone who may write contacts.
        if account.partner_id != payee:
            return self.env._(
                "Payment %(payment)s: the bank account %(account)s belongs to %(holder)s, not to %(payee)s.",
                payment=label, account=account.acc_number,
                holder=account.partner_id.display_name, payee=payee.display_name or self.env._("the payee"),
            )
        if not account.active:  # Odoo's Delete archives an account (base/models/res_bank.py, `unlink`)
            return self.env._(
                "Payment %(payment)s: the bank account %(account)s of %(payee)s was deleted or archived. Choose another one.",
                payment=label, account=account.acc_number, payee=payee.display_name)
        if not account.allow_out_payment and account._vinsetra_own_company():
            return self.env._(
                "Payment %(payment)s: the bank account %(account)s of %(payee)s is not trusted. A person with the right "
                "'Bank / Validate bank account' must trust it first (Send Money on the bank account).",
                payment=label, account=account.acc_number, payee=payee.display_name)
        if not account.allow_out_payment:
            return self.env._(
                "Payment %(payment)s: the bank account %(account)s of %(payee)s is not trusted. A person other than "
                "the ones who entered or changed it must trust it first (Send Money on the bank account).",
                payment=label, account=account.acc_number, payee=payee.display_name,
            )
        return None

    def _vinsetra_check_recipients(self, again=False):
        """Refuses these payments, all of them in one message, when the money of any may not go where it names; returns
        those it judged. A payment that takes no money out of a bank (cash, a credit card, money in) has no recipient
        account and is left alone, and so, unless `again`, is the recipient the guard let through already."""
        judged = self.sudo()._vinsetra_money_out().filtered(
            lambda payment: again or payment.vinsetra_sent_to != payment._vinsetra_recipient())
        refusals = [refusal for payment in judged if (refusal := payment._vinsetra_refusal())]
        if refusals:
            raise ValidationError("\n".join(refusals))
        return judged

    @api.constrains(*CHECKED)
    def _check_vinsetra_recipient_account(self):
        if self._vinsetra_deferred():
            return
        # Every user, the administrator and the superuser included: the rule is on the money, not on a role. Customer
        # refunds too, or the partner type `customer` would be a way round it.
        judged = self.filtered(lambda payment: payment._vinsetra_left())._vinsetra_check_recipients()
        if judged.partner_bank_id:
            # Somebody may be changing an account at this moment, unseen by this transaction, and their check of sent
            # payments (res_partner_bank.py, `_vinsetra_check_sent_payments`) does not see this one. Both write the account's
            # row, so PostgreSQL refuses the later of the two, and Odoo runs that call again (service/model.py, `retrying`).
            self.env.cr.execute("UPDATE res_partner_bank SET write_date = write_date WHERE id = ANY(%s)",
                                [sorted(judged.partner_bank_id.ids)], log_exceptions=False)
