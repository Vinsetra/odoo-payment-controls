"""The judgment of a vendor bill when it is posted, the approval, and the approval requests.

Odoo posts a document by writing its state (account/models/account_move.py, `_post`: `to_post.write({'state': 'posted',
...})`), whoever posts it: the button Confirm, a batch, the scheduled action that posts documents dated in the future
(`_autopost_draft_entries`, as the superuser). The module judges each vendor bill and purchase receipt on that write: it
adds up the posted bills of the same supplier (its commercial entity) under the same company in every 30-day period that
holds the bill's date, and the bill needs approval when one of those sums is above the company's limit. The bills of a
batch are judged in the order of their dates, each with those before it. A bill dated earlier than bills posted before it
is judged with them, so a split across the bill's date does not get through. A bill reset to draft with its payment still
matched counts too: Odoo keeps the match (`button_draft`).

A bill is paid by its payable lines, so the module reads them beside the bill's total, which leaves some lines out
(`_compute_amount`): the supplier is whoever the bill is made out to and whoever those lines are owed to, and the bill counts
at the largest of what it books, what those lines owe, and both at the company's rate of its date, for a rate can be typed on
the bill.

The judgment is stored with what it was made on (`vinsetra_judged_key`: type, company, suppliers, date and amounts), and the
approval with what it was given on, the recipient bank account too. A bill waits while it is posted and open, the limit
is set, and it needs approval or was changed after it was judged, unless an approval was given on what it is now. A bill is
open too while the entry that settles it is a draft: such an entry can be rewritten before it is posted again. The
bank account of a posted bill can be changed, and code can change the rest; every check reads the bill as it is, so such a
change makes the bill wait again, and the person who made it does not approve it (`_vinsetra_approval_watch`).

One change is followed instead: the supplier of a bill becomes another contact record, because contacts were merged
(base_partner_merge.py) or a contact moved to another company (res_partner.py). The bill is the same and nobody touched it, so
it is judged again with the bills of the supplier it has now, and waits only if their sum is above the limit. The bills of the
supplier that got the others are judged again where their sum has grown by it. A bill that needed approval before still does,
and an approval given for the supplier it had is asked again.

The person who posted a bill does not approve its payment. When the superuser posts (the scheduled action), that person
is the one who last wrote the bill before Odoo's posting began, or, for the copy Odoo makes of a recurring bill, the person
behind the bill it copies.

The approval requests are activities of the module's own type, one per waiting bill, for the approver who may approve
it. They tell the approver; they do not hold anything. The hold is on the payment (account_payment.py), on the link of a
payment with the bill (`matched_payment_ids`) and on the match of a payment with the bill
(account_partial_reconcile.py), read from the stored fields.
"""

from collections import defaultdict
from contextlib import contextmanager
from datetime import timedelta

from odoo import SUPERUSER_ID, Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.misc import formatLang

from .common import (
    APPROVE_TYPE,
    COMPUTE_KEY,
    COMPUTING,
    CREDIT_NOTE,
    DAYS,
    JUDGED_TYPES,
    OPEN,
    PAID_BY_A_DRAFT,
    POSTERS_KEY,
    SENT,
    UNPAID,
    WATCHED_KEY,
    Posters,
    Watched,
    computing,
    exchanging,
    key_amount,
    money_lines,
    stamped,
    stamping,
)

# What the module records on a bill. Nobody sets them by hand, superuser code included.
STORED = (
    "vinsetra_judged_key", "vinsetra_approval_needed", "vinsetra_judged_total", "vinsetra_posted_by_id",
    "vinsetra_changed_by_ids", "vinsetra_approved_by_id", "vinsetra_approved_at", "vinsetra_approved_key",
)
# What the module reads and Odoo computes. Only the superuser, and Odoo's own computation (`_compute_amount`), may write them
# on a document the module judges or lets settle a bill.
COMPUTED = ("amount_total", "amount_total_signed", "amount_residual", "payment_state")
# Odoo's own block of a payment and its end write these as the user (account/models/account_move.py,
# `action_toggle_block_payment`).
BLOCK = ("blocked", "not_paid")
# The status of the bills made in Odoo's Invoicing app before Accounting was installed. Odoo never computes it anew
# (account/models/account_move.py, `_compute_payment_state`) and offers no payment of such a bill.
LEGACY = "invoicing_legacy"
# A write of one of these on a posted document may change what it was judged on (`_vinsetra_approval_may_change`).
CHANGES = (
    "partner_id", "invoice_date", "date", "line_ids", "invoice_line_ids", "partner_bank_id", "company_id", "journal_id",
    "currency_id",
)


class AccountMove(models.Model):
    _inherit = "account.move"

    vinsetra_judged_key = fields.Char(
        string="Judged as", readonly=True, copy=False, groups="base.group_user",
        help="The type, company, supplier, date and amounts the bill was judged on when it was posted. Odoo sets it.")
    vinsetra_approval_needed = fields.Boolean(
        string="Payment approval needed", readonly=True, copy=False, groups="base.group_user",
        help="When the bill was posted, the supplier's bills came to more than the limit in a 30-day period. Odoo sets it.")
    vinsetra_judged_total = fields.Monetary(
        string="Supplier's bills in 30 days", readonly=True, copy=False, currency_field="company_currency_id",
        groups="base.group_user",
        help="The largest sum of the supplier's posted bills in a 30-day period that holds this bill's date, when it was "
             "posted. Odoo sets it.")
    vinsetra_posted_by_id = fields.Many2one(
        "res.users", string="Posted by", readonly=True, copy=False, groups="base.group_user",
        help="Who posted the bill. That person cannot approve its payment. Odoo sets it.")
    vinsetra_changed_by_ids = fields.Many2many(
        "res.users", "vinsetra_account_move_changed_by_rel", "move_id", "user_id", string="Changed after posting by",
        readonly=True, copy=False, groups="base.group_user",
        help="Who changed the supplier, the date, the amounts or the bank account of the bill after it was posted, by the "
             "bill itself, its contact or the number of the account. These people cannot approve its payment. Odoo sets it.")
    vinsetra_approved_by_id = fields.Many2one(
        "res.users", string="Payment approved by", readonly=True, copy=False, groups="base.group_user")
    vinsetra_approved_at = fields.Datetime(
        string="Payment approved on", readonly=True, copy=False, groups="base.group_user")
    vinsetra_approved_key = fields.Char(
        string="Approved as", readonly=True, copy=False, groups="base.group_user",
        help="What the approval was given on: the bill as judged and its recipient bank account. Odoo sets it.")
    vinsetra_payment_waiting = fields.Boolean(
        string="Waiting for approval", compute="_compute_vinsetra_approval",
        search="_search_vinsetra_payment_waiting", groups="base.group_user")
    vinsetra_payment_held = fields.Boolean(
        string="Payment held", compute="_compute_vinsetra_approval", groups="base.group_user")
    vinsetra_can_approve = fields.Boolean(compute="_compute_vinsetra_approval", groups="base.group_user")
    vinsetra_approval_note = fields.Char(compute="_compute_vinsetra_approval", groups="base.group_user")
    vinsetra_approval_shown = fields.Char(
        compute="_compute_vinsetra_approval", groups="base.group_user",
        help="What the approver sees and approves; the button Approve payment sends it back.")

    # ---- what a bill is judged on

    def _vinsetra_approval_rules(self):
        """The company whose limit and approver apply: the root of the bill's company, so that a branch has no limit of
        its own."""
        self.ensure_one()
        return self.company_id.root_id

    def _vinsetra_approval_approver(self):
        """The approver of the bill's company; nobody when the user is archived."""
        return self._vinsetra_approval_rules().vinsetra_approver_id.filtered("active")

    def _vinsetra_approval_approver_name(self):
        return self._vinsetra_approval_approver().name or self.env._(
            "an approver (none is set: Settings > Invoicing > Vendor Payments)")

    def _vinsetra_approval_nobody(self):
        """Why nobody approves: no approver is named, or the one named is archived."""
        named = self._vinsetra_approval_rules().vinsetra_approver_id
        if named:
            return self.env._(
                "%(user)s, the approver, is archived; an administrator names another one in Settings > Invoicing > Vendor "
                "Payments", user=named.name)
        return self.env._("no approver is set; an administrator names one in Settings > Invoicing > Vendor Payments")

    def _vinsetra_approval_until(self):
        """What the hold of these waiting bills lasts for, in the words that follow "held": the approver's approval, or the
        bills themselves where that person may not give it, or nobody is named."""
        bills = ", ".join(self.mapped("display_name"))
        approver = self[:1]._vinsetra_approval_approver()
        if approver and not any(bill._vinsetra_approval_barred(approver) for bill in self):
            return self.env._("until %(approver)s approves the payment of %(bills)s", approver=approver.name, bills=bills)
        return self.env._("by %(bills)s: the banner there says who can approve the payment", bills=bills)

    def _vinsetra_approval_day(self):
        self.ensure_one()
        return self.invoice_date or self.date

    def _vinsetra_approval_owed(self):
        """The lines that say what the document owes: those Odoo pays and reads the open amount from (`payment_term`),
        whatever the type of their account is now, and every other line on a payable account. They keep the prefetch of
        the lines, which `filtered` drops: else each of 200 bills of one payment would be read by a query of its own."""
        lines = self.line_ids
        return lines.filtered(
            lambda line: line.display_type == "payment_term" or line.account_type == "liability_payable"
        ).with_prefetch(lines._prefetch_ids)

    def _vinsetra_approval_suppliers(self):
        """The commercial entities the document is owed to, as the contacts are now: that of the contact it is made out to
        and those of its payable lines. They part when that contact moves to another company: the lines keep the entity it
        had (account/models/account_move_line.py, `_compute_partner_id`; account/models/partner.py, `write`)."""
        return (self.partner_id | self._vinsetra_approval_owed().partner_id).commercial_partner_id

    def _vinsetra_approval_owes(self, net=False):
        """What the payable lines owe: under False in the company's currency, and under each currency of the lines. Without
        `net` a line that owes nothing (a debit) lowers nothing."""
        self.ensure_one()
        owes = defaultdict(float, {False: 0.0})
        for line in self._vinsetra_approval_owed():
            for currency, amount in ((False, line.balance), (line.currency_id, line.amount_currency)):
                owes[currency] -= amount if net else min(amount, 0.0)
        return owes

    def _vinsetra_approval_bill_key(self):
        self.ensure_one()
        own = self.company_currency_id
        amounts = [("total", own, abs(self.amount_total_signed))] + [
            ("in %d" % currency.id if currency else "owed", currency or own, amount)
            for currency, amount in sorted(self._vinsetra_approval_owes().items(), key=lambda owed: owed[0] and owed[0].id)]
        return "|".join((
            self.move_type, str(self.company_id.id), "+".join(map(str, sorted(self._vinsetra_approval_suppliers().ids))),
            str(self._vinsetra_approval_day()),
            *("%s %s" % (name, key_amount(amount, currency)) for name, currency, amount in amounts),
        ))

    def _vinsetra_approval_given_key(self):
        """The bill as judged, and its recipient bank account: the record and its number (res_partner_bank.py)."""
        bank = self.partner_bank_id
        return "%s|%d %s" % (self._vinsetra_approval_bill_key(), bank.id or 0, bank.sanitized_acc_number or "")

    def _vinsetra_approval_amount(self):
        """What the bill counts in its supplier's sums: the largest of what it books, what its payable lines owe, and both
        at the company's rate of its date (the rate of the bill can be typed: `invoice_currency_rate`)."""
        self.ensure_one()
        own, day = self.company_currency_id, self._vinsetra_approval_day()

        def at_rate(currency, amount):
            return currency._convert(amount, own, self.company_id, day)

        owes = self._vinsetra_approval_owes()
        return max(
            abs(self.amount_total_signed), owes.pop(False), at_rate(self.currency_id or own, abs(self.amount_total)),
            sum(at_rate(currency, amount) for currency, amount in owes.items()))

    def _vinsetra_approval_limit_on(self):
        self.ensure_one()
        return self.company_currency_id.compare_amounts(self._vinsetra_approval_rules().vinsetra_approval_limit, 0.0) > 0

    def _vinsetra_approval_open(self):
        """Still to be paid by its own lines: a link to a payment with no journal entry marks a bill paid (OPEN) and
        leaves its amount open, and a match with an entry that is not posted pays nothing yet (PAID_BY_A_DRAFT)."""
        self.ensure_one()
        return (self.payment_state in UNPAID
                or not (self.currency_id or self.company_currency_id).is_zero(self.amount_residual)
                or any(entry.state != "posted" for entry in self._vinsetra_approval_settled_by().debit_move_id.move_id))

    def _vinsetra_approval_lacking(self):
        """Whether this bill, open or settled, needs an approval that it does not have."""
        self.ensure_one()
        if self.state != "posted" or not self.vinsetra_judged_key or not self._vinsetra_approval_limit_on():
            return False
        if self.vinsetra_approved_key and self.vinsetra_approved_key == self._vinsetra_approval_given_key():
            return False
        return self.vinsetra_approval_needed or self.vinsetra_judged_key != self._vinsetra_approval_bill_key()

    def _vinsetra_approval_waits(self):
        """Whether this bill waits for approval. Read it on a sudo record: it decides for every user."""
        self.ensure_one()
        return self._vinsetra_approval_open() and self._vinsetra_approval_lacking()

    def _vinsetra_approval_waiting(self):
        return self.filtered(lambda move: move.sudo()._vinsetra_approval_waits())

    @api.model
    def _vinsetra_approval_owed_to(self, contacts, domain):
        """The bills that match the domain and are made out to these contacts or owed to them by a payable line. Two
        searches, for PostgreSQL finds the bills of a contact by an index in each, and in one search for either it reads
        all bills."""
        Move = self.env["account.move"].sudo()
        domain = [("move_type", "in", JUDGED_TYPES), *domain]
        owed = [("partner_id", "in", contacts.ids),
                "|", ("display_type", "=", "payment_term"), ("account_id.account_type", "=", "liability_payable")]
        return Move.search([("partner_id", "in", contacts.ids), *domain]) | Move.search([("line_ids", "any", owed), *domain])

    @api.model
    def _vinsetra_approval_search_waiting(self, domain, contacts=None):
        """The bills that match the domain and wait for approval, those owed to these contacts when they are given. The bills
        settled by a draft are searched apart, for the reason given above."""
        Move = self.env["account.move"].sudo()
        domain = [("state", "=", "posted"), ("vinsetra_judged_key", "!=", False), *domain]
        bills = Move.browse()
        for still_open in (OPEN, PAID_BY_A_DRAFT):
            asked = [*domain, *still_open]
            bills |= Move.search(asked) if contacts is None else self._vinsetra_approval_owed_to(contacts, asked)
        return bills._vinsetra_approval_waiting()

    @api.model
    def _vinsetra_approval_contacts(self, domain):
        """Contacts, the archived ones too: an archived contact keeps its bills."""
        return self.env["res.partner"].sudo().with_context(active_test=False).search(domain)

    @api.model
    def _vinsetra_approval_waiting_for(self, company, entities):
        """The bills under the root of the company that wait for approval and are owed to these commercial entities. They are
        taken as they are: a write over the API can name as an entity a contact that has another entity itself."""
        rules = company.root_id.sudo()
        if not entities or rules.currency_id.compare_amounts(rules.vinsetra_approval_limit, 0.0) <= 0:
            return self.env["account.move"].sudo()
        contacts = self._vinsetra_approval_contacts([("commercial_partner_id", "in", entities.ids)])
        return self._vinsetra_approval_search_waiting([("company_id", "child_of", rules.id)], contacts)

    # ---- the judgment

    def _vinsetra_approval_settled_by(self):
        """The matches of what these bills owe. The entry Odoo makes for a tax due on payment is matched with another line of
        the bill (account/models/account_partial_reconcile.py, `_create_tax_cash_basis_moves`) and settles nothing."""
        return self._vinsetra_approval_owed().matched_debit_ids

    def _vinsetra_approval_books_nothing(self, entry):
        """Whether this entry, matched with the bill, moves no money: a credit note, or the exchange difference entry Odoo made
        for a match of the bill, with no line on an account money moves through (common.py, `money_lines`). The lines of the
        second stay as Odoo made them (account_move_line.py, `_vinsetra_approval_differences`)."""
        self.ensure_one()
        made_by_odoo = self._vinsetra_approval_settled_by().exchange_move_id
        return (entry.move_type == CREDIT_NOTE or entry in made_by_odoo) and not money_lines(entry.line_ids)

    def _vinsetra_approval_has_money(self):
        """Whether money is matched with this bill, or a payment sent out is linked to it."""
        self.ensure_one()
        return any(
            not self._vinsetra_approval_books_nothing(entry)
            for entry in self._vinsetra_approval_settled_by().debit_move_id.move_id
        ) or any(payment._vinsetra_approval_sent_out() for payment in self.matched_payment_ids)

    def _vinsetra_approval_window_total(self, pending, counted):
        """The largest sum of the supplier's bills, posted or paid, in a period of DAYS days that holds this bill's date;
        `pending` are the bills of the same batch not judged yet. A bill reset to draft keeps its matches (`button_draft`), as
        does one cancelled by a write of its state, so it counts while money is matched with it. The button Cancel, Delete
        and a change of the amount remove the matches, and the payment then is one without a bill. A document with no
        supplier, as a purchase receipt may be, is judged by itself.

        `counted`: a dict that one call shares between its bills. It keeps the day and amount of each bill read, or None for
        a bill that does not count, since a supplier with hundreds of open bills would have each read hundreds of times."""
        self.ensure_one()
        day = self._vinsetra_approval_day()
        span = timedelta(days=DAYS - 1)
        contacts = self._vinsetra_approval_contacts([
            ("commercial_partner_id", "in", self._vinsetra_approval_suppliers().ids)])
        # By the day each bill is judged on: its bill date, or its accounting date when it has none.
        others = self._vinsetra_approval_owed_to(contacts, [
            ("state", "in", ("draft", "posted", "cancel")),
            ("company_id", "child_of", self._vinsetra_approval_rules().id),
            "|", "&", ("invoice_date", ">=", day - span), ("invoice_date", "<=", day + span),
            "&", "&", ("invoice_date", "=", False), ("date", ">=", day - span), ("date", "<=", day + span),
            ("id", "not in", list(pending)),
        ])
        for bill in others | self:
            if bill.id not in counted:
                counts = bill == self or bill.state == "posted" or bill._vinsetra_approval_has_money()
                counted[bill.id] = (bill._vinsetra_approval_day(), bill._vinsetra_approval_amount()) if counts else None
        amounts = [counted[bill.id] for bill in others | self if counted[bill.id]]
        starts = {when for when, _amount in amounts if day - span <= when <= day}
        return max(sum(amount for when, amount in amounts if start <= when <= start + span) for start in starts)

    def _vinsetra_approval_lock_suppliers(self):
        """Makes two transactions that judge bills of one supplier at the same moment take turns. Neither sees the other's
        bill, so each would find its own sum under the limit. Both write the supplier's row, so PostgreSQL refuses the
        second one, and Odoo runs that call again, with the first bill in sight (service/model.py, `retrying`). A lock alone
        (`SELECT ... FOR UPDATE`) would make the second wait and then go on without seeing the bill."""
        suppliers = self.filtered(lambda move: move._vinsetra_approval_limit_on())._vinsetra_approval_suppliers()
        for supplier_id in sorted(suppliers.ids):  # always in one order, so that two batches do not block each other
            self.env.cr.execute(
                "UPDATE res_partner SET write_date = write_date WHERE id = %s", [supplier_id], log_exceptions=False)

    def _vinsetra_approval_judge(self, posters):
        moves = self.sudo()
        batch = moves.filtered(lambda move: move.move_type in JUDGED_TYPES)
        batch = batch.sorted(lambda move: (move._vinsetra_approval_day(), move.id))
        batch._vinsetra_approval_lock_suppliers()
        # A bill paid before it was reset to draft counts for all of them: its money has left.
        pending = set(batch.filtered(lambda move: not move._vinsetra_approval_has_money()).ids)
        counted = {}
        for move in batch:
            pending.discard(move.id)
            total, needed = 0.0, False
            if move._vinsetra_approval_limit_on():
                total = move._vinsetra_approval_window_total(pending, counted)
                limit = move._vinsetra_approval_rules().vinsetra_approval_limit
                needed = move.company_currency_id.compare_amounts(total, limit) > 0
            stamping(move).write({
                "vinsetra_judged_key": move._vinsetra_approval_bill_key(),
                "vinsetra_approval_needed": needed,
                "vinsetra_judged_total": total,
                "vinsetra_posted_by_id": (posters.get(move.id) or self.env.user).id,
                "vinsetra_changed_by_ids": [Command.clear()],
            })
        # After the bills: what is posted together with the bill it settles is read against the judgment of that bill.
        moves.filtered(lambda move: move.move_type == CREDIT_NOTE)._vinsetra_approval_check_credit_notes()
        moves._vinsetra_approval_check_settling()
        batch._vinsetra_approval_sync_requests()

    @api.model
    def _vinsetra_approval_judged_under(self, contacts):
        """The posted bills of these contacts, and of those under them or with one of them as their entity, by their id: what
        each is now, and the sum it stands in, read where a larger one could make it wait. Taken before the contacts change
        (`_vinsetra_approval_follow_supplier`)."""
        contacts = self._vinsetra_approval_contacts([
            "|", ("id", "child_of", contacts.ids), ("commercial_partner_id", "in", contacts.ids)])
        bills = self._vinsetra_approval_owed_to(contacts, [("state", "=", "posted"), ("vinsetra_judged_key", "!=", False)])
        counted = {}
        return {bill.id: (bill._vinsetra_approval_bill_key(),
                          bill._vinsetra_approval_window_total((), counted) if bill._vinsetra_approval_follows() else 0.0)
                for bill in bills}

    def _vinsetra_approval_follows(self):
        """Whether a larger sum of its supplier's bills makes this judged bill wait: one posted while the limit was off (its
        sum is 0) stays free."""
        self.ensure_one()
        return (self._vinsetra_approval_open() and self._vinsetra_approval_limit_on()
                and not self.company_currency_id.is_zero(self.vinsetra_judged_total))

    @api.model
    def _vinsetra_approval_follow_supplier(self, before):
        """After the contacts changed, judges the bills that were as judged before it (`before`: what each bill was,
        `_vinsetra_approval_judged_under`) with the bills of the supplier they have now: those that got another supplier, and
        those whose own supplier got more bills beside them. A bill that somebody changed after it was posted waits as it
        did. The person who gave a bill another supplier this way approves neither."""
        if not before:
            return
        bills = self.sudo().browse(before).exists()
        as_judged = bills.filtered(lambda move: move.vinsetra_judged_key == before[move.id][0])
        (bills - as_judged).filtered(
            lambda move: move._vinsetra_approval_bill_key() != before[move.id][0])._vinsetra_approval_note_changer()
        counted = {}
        for move in as_judged:
            key, compare = move._vinsetra_approval_bill_key(), move.company_currency_id.compare_amounts
            other_supplier, values = key != move.vinsetra_judged_key, {}
            if other_supplier:
                values["vinsetra_judged_key"] = key
                if self.env.uid != SUPERUSER_ID:
                    values["vinsetra_changed_by_ids"] = [Command.link(self.env.uid)]
            if move._vinsetra_approval_follows():
                total = move._vinsetra_approval_window_total((), counted)
                if other_supplier or compare(total, before[move.id][1]) > 0:
                    above = compare(total, move._vinsetra_approval_rules().vinsetra_approval_limit) > 0
                    values.update(vinsetra_judged_total=total, vinsetra_approval_needed=move.vinsetra_approval_needed or above)
            if values:
                stamping(move).write(values)
        as_judged._vinsetra_approval_sync_requests()

    def _vinsetra_approval_forget(self):
        """A bill that leaves posted forgets its judgment and its approval: posted again, it is judged again. A bill settled by
        an entry that leaves posted is open again (`_vinsetra_approval_open`); the match stays, as in Odoo, so that Pay does not
        propose the whole bill after a correction of the entry."""
        moves = self.sudo()
        marked = moves.filtered(lambda move: move.vinsetra_judged_key or move.vinsetra_approved_key)
        if marked:
            stamping(marked).write(dict.fromkeys(STORED, False))
        (moves | moves._vinsetra_approval_settles())._vinsetra_approval_sync_requests()

    def _vinsetra_approval_settles(self):
        """The bills these entries are matched with, by a line that says what the bill owes."""
        lines = self.sudo().line_ids.matched_credit_ids.credit_move_id
        bills = lines.move_id.filtered(lambda move: move.move_type in JUDGED_TYPES)
        return (lines & bills._vinsetra_approval_owed()).move_id

    def _vinsetra_approval_lowers(self, bill):
        """Whether this is a credit note that lowers what is owed on the bill: one of the bill's supplier that books no money.
        It is the one entry that may settle a bill without its approval."""
        self.ensure_one()
        suppliers = self._vinsetra_approval_suppliers()
        return bool(self.move_type == CREDIT_NOTE and suppliers and suppliers <= bill._vinsetra_approval_suppliers()
                    and not money_lines(self.line_ids))

    def _vinsetra_approval_check_settling(self):
        """Refuses the posting of these entries where one of them was matched as a draft and settles a bill that lacks its
        approval: a match is judged when it is made (account_partial_reconcile.py), and the bill can come to lack its approval
        after that, by this same posting too. Odoo's own exchange difference entry is matched first and posted then, or posted
        together with the bill or the entry that was a draft (account/models/account_move.py, `_post`)."""
        if exchanging(self.env):
            return
        lacking = self._vinsetra_approval_settles().filtered(lambda bill: bill._vinsetra_approval_lacking())
        for entry in lacking.line_ids.matched_debit_ids.debit_move_id.move_id & self.sudo():
            for bill in entry._vinsetra_approval_settles() & lacking:
                if entry.move_type != CREDIT_NOTE and bill._vinsetra_approval_books_nothing(entry):
                    continue
                if not entry._vinsetra_approval_lowers(bill):
                    raise ValidationError(self.env._(
                        "%(entry)s settles bill %(bill)s, whose payment nobody approved, so it cannot be confirmed yet. If the "
                        "bill is a draft, confirm the bill first. Confirm %(entry)s after the approval of %(approver)s, or "
                        "remove its match with the bill (Unreconcile).",
                        entry=entry.display_name, bill=bill.display_name, approver=bill._vinsetra_approval_approver_name()))

    # ---- a posted document that changes

    def _vinsetra_approval_may_change(self, vals):
        """Whether a write of these values can change what a posted document was judged or approved on: one of CHANGES, or a
        field after which Odoo computes the supplier's entity or the bank account again. A new payment method, for example,
        puts the supplier's first account on the bill (account/models/account_move.py, `_compute_partner_bank_id`): the form
        writes both, a program may write the method alone."""
        computed = {self._fields[name] for name in ("commercial_partner_id", "partner_bank_id")}
        return any(name in CHANGES or name in self._fields and not computed.isdisjoint(
            self.pool.get_dependent_fields(self._fields[name])) for name in vals)

    @contextmanager
    def _vinsetra_approval_watch(self):
        """Compares these posted documents before and after a write of them or of their lines, and gives the context for
        that write: what it writes on the lines is compared once, at its end, not line by line.

        A bill that is no longer what it was takes the person who changed it off its approvers. What a posted bill owes is
        not lowered while the limit is on: Odoo reads the open amount from the payable lines, so a line moved to another
        account, deleted or balanced by a new one would make the bill look paid."""
        outer = self.env.context.get(WATCHED_KEY)
        outer = outer if isinstance(outer, Watched) else Watched()
        documents = self.sudo().filtered(
            lambda move: move.id not in outer and move.state == "posted" and move.move_type in (*JUDGED_TYPES, CREDIT_NOTE))
        bills = documents.filtered(lambda move: move.move_type in JUDGED_TYPES)
        booked = {note: note._vinsetra_approval_booked() for note in documents - bills}
        # Posted before the module was installed: what it is now needs no approval, what it becomes does.
        unjudged = {bill: bill._vinsetra_approval_bill_key() for bill in bills if not bill.vinsetra_judged_key}
        before = {bill: (bill._vinsetra_approval_given_key(), bill._vinsetra_approval_owes(net=True)) for bill in bills}
        yield {WATCHED_KEY: Watched(outer | set(self.ids))}
        documents = documents.filtered(lambda move: move.state == "posted")
        for bill, key in unjudged.items():
            # Only a bill that changed gets a key: Odoo writes every bill a contact ever had when the contact joins a company.
            if bill in documents and bill._vinsetra_approval_bill_key() != key:
                stamping(bill).write({"vinsetra_judged_key": key})
        (documents - bills)._vinsetra_approval_check_credit_notes(booked)
        changed = self.sudo().browse()
        for bill in bills & documents:
            key, owed = before[bill]
            owes = bill._vinsetra_approval_owes(net=True)
            if bill._vinsetra_approval_limit_on() and any(
                    (currency or bill.company_currency_id).compare_amounts(owes[currency], amount) < 0
                    for currency, amount in owed.items()):
                raise UserError(self.env._(
                    "Bill %(bill)s is posted, so what it owes cannot be lowered: reset it to draft to change it, or match it "
                    "with a credit note.", bill=bill.display_name))
            if bill._vinsetra_approval_given_key() != key:
                changed |= bill
        changed._vinsetra_approval_note_changer()

    def _vinsetra_approval_note_changer(self):
        """The current user changed what the approval of these bills is given on, and does not approve them."""
        if self and self.env.uid != SUPERUSER_ID:
            stamping(self.sudo()).write({"vinsetra_changed_by_ids": [Command.link(self.env.uid)]})
        self.sudo()._vinsetra_approval_sync_requests()

    def _vinsetra_approval_booked(self):
        """What the lines on accounts money moves through (common.py, `money_lines`) book: under False in the company's currency,
        and under each currency of the lines; empty when there is no such line."""
        self.ensure_one()
        books = defaultdict(float)
        for line in money_lines(self.line_ids):
            books[False] += abs(line.balance)
            books[line.currency_id] += abs(line.amount_currency)
        return books

    def _vinsetra_approval_check_credit_notes(self, booked=None):
        """A posted credit note owes the supplier nothing (Odoo would pay out one with a negative total), and one that settles
        a bill without its approval, or a bill reset to draft, does not book more money than it did (common.py, `money_lines`).
        `booked`: what each note booked before this write; the bill was free or approved when they were matched."""
        for note in self.filtered(lambda move: move._vinsetra_approval_limit_on()):
            if any((currency or note.company_currency_id).compare_amounts(amount, 0.0) > 0
                    for currency, amount in note._vinsetra_approval_owes(net=True).items()):
                raise ValidationError(self.env._(
                    "Credit note %(note)s would owe %(supplier)s money: enter it as a vendor bill.",
                    note=note.display_name, supplier=note.partner_id.display_name))
            books, before = note._vinsetra_approval_booked(), booked and booked.get(note)
            if not books or before and all(
                    (currency or note.company_currency_id).compare_amounts(amount, before.get(currency, 0.0)) <= 0
                    for currency, amount in books.items()):
                continue
            bills = note._vinsetra_approval_settles()
            names = {"note": note.display_name, "account": money_lines(note.line_ids)[:1].account_id.display_name}
            lacking = bills.filtered(lambda bill: bill._vinsetra_approval_lacking())
            if lacking:
                raise ValidationError(self.env._(
                    "Credit note %(note)s settles bill %(bill)s, whose payment nobody approved, so it cannot book money on "
                    "%(account)s. To do that, remove the match first (Unreconcile).", bill=lacking[0].display_name, **names))
            drafts = bills.filtered(lambda bill: bill.state != "posted")
            if drafts:
                raise ValidationError(self.env._(
                    "Credit note %(note)s books money on %(account)s, and bill %(bill)s, matched with it, is not posted: "
                    "confirm the bill first, or remove the match (Unreconcile).", bill=drafts[0].display_name, **names))

    def _vinsetra_approval_check_values(self, vals):
        """Refuses what no person writes on these documents: the module's own records, the amounts and the payment status
        Odoo computes, and a new type of a document that is posted or matched, which would never be judged. While the limit
        is on, a posted bill also keeps its supplier, and a bill reset to draft or cancelled with a payment matched keeps
        its supplier and its day: it counts in that supplier's sums (`_vinsetra_approval_window_total`). A bill and a credit
        note matched with each other keep their supplier too, and a posted or matched document keeps its company."""
        if any(name in vals for name in STORED):
            raise UserError(self.env._(
                "Odoo records the judgment and the approval of a bill's payment; they cannot be set by hand."))
        kinds = (*JUDGED_TYPES, CREDIT_NOTE)
        typed = [name for name in COMPUTED if name in vals]
        if typed and not self.env.su and not computing(self.env):
            for move in self.sudo():
                if move.move_type in kinds and any(move._vinsetra_approval_typed(name, vals[name]) for name in typed):
                    move._vinsetra_approval_refuse_computed()
        if not self.env.su and any(name in vals for name in ("partner_id", "invoice_date", "date", "company_id", "journal_id")):
            for move in self.sudo():
                move._vinsetra_approval_check_place(vals)
        if "move_type" in vals:
            for move in self.sudo():
                if (move.move_type != vals["move_type"] and (move.move_type in kinds or vals["move_type"] in kinds)
                        and (move.state == "posted" or move._vinsetra_approval_matched())):
                    raise UserError(self.env._(
                        "%(document)s is posted or matched with a payment, so its type cannot change: reset it to draft and "
                        "remove its matches first.", document=move.display_name))

    def _vinsetra_approval_refuse_computed(self):
        raise UserError(self.env._(
            "Odoo computes the amounts and the payment status of %(document)s; they cannot be set by hand.",
            document=self.display_name))

    def _vinsetra_approval_typed(self, name, value):
        """Whether this value of a computed field is somebody's own. Two values of the payment status come from Odoo: its block of
        a payment (BLOCK), and "paid" from the form of a draft that is settled, or matched in part and corrected to the matched
        amount, where another status is stored ("reversed" after a credit note, "partial"): for the form's unsaved copy Odoo
        finds no match (account/models/account_move.py, `_compute_payment_state`), so `write` has it computed again."""
        self.ensure_one()
        # Compared as Odoo stores them: a sum of cents has a remainder far behind the point.
        stored, value = self[name], self._fields[name].convert_to_cache(value, self)
        if name == "payment_state" and (value in BLOCK or value == "paid" and self.state == "draft" and (
                stored not in UNPAID or self._vinsetra_approval_matched())):
            return False
        return stored != value

    def _vinsetra_approval_check_place(self, vals):
        """Where a bill counts, its company, its supplier and its day, against a write of them
        (`_vinsetra_approval_check_values`), and the supplier of a bill and of a credit note while they are matched."""
        self.ensure_one()
        if self.move_type not in (*JUDGED_TYPES, CREDIT_NOTE) or not self._vinsetra_approval_limit_on():
            return
        # Odoo lets the journal of a posted document change when its number is taken off in the same write
        # (account/models/account_move.py, `write`), and the company follows the journal.
        named = {name: self[name].browse(self._fields[name].convert_to_cache(vals[name], self) or ())
                 for name in ("company_id", "journal_id") if name in vals}
        company = named.get("company_id", self.company_id) | named.get("journal_id", self.journal_id).company_id
        if company.root_id != self.company_id.root_id and (self.state == "posted" or self._vinsetra_approval_matched()):
            raise UserError(self.env._(
                "%(document)s is posted or matched, so it stays in %(company)s: reset it to draft and remove its matches "
                "(Unreconcile) first.", document=self.display_name, company=self.company_id.name))
        new = {name: self._fields[name].convert_to_cache(vals[name], self) if name in vals else self[name]
               for name in ("invoice_date", "date")}
        partner = self.env["res.partner"].browse(
            self._fields["partner_id"].convert_to_cache(vals["partner_id"], self) if "partner_id" in vals else self.partner_id.id)
        other_supplier = partner != self.partner_id
        other_entity = partner.commercial_partner_id != self.partner_id.commercial_partner_id
        if self.move_type == CREDIT_NOTE:
            bills = self._vinsetra_approval_settles()
            if other_entity and bills:
                raise UserError(self.env._(
                    "%(note)s is matched with %(bill)s: remove the match (Unreconcile) before you change its supplier.",
                    note=self.display_name, bill=bills[0].display_name))
        elif self.state == "posted":
            if other_supplier:
                raise UserError(self.env._(
                    "Bill %(bill)s is posted, so its supplier cannot change: reset it to draft first.",
                    bill=self.display_name))
        elif other_entity and self._vinsetra_approval_settled_by() and not self._vinsetra_approval_has_money():
            raise UserError(self.env._(
                "%(note)s is matched with %(bill)s: remove the match (Unreconcile) before you change the supplier of the bill.",
                bill=self.display_name, note=self._vinsetra_approval_settled_by().debit_move_id.move_id[0].display_name))
        elif (other_supplier or (new["invoice_date"] or new["date"]) != self._vinsetra_approval_day()) \
                and self._vinsetra_approval_has_money():
            raise UserError(self.env._(
                "A payment is matched with bill %(bill)s: remove the match (Unreconcile) before you change the supplier or the "
                "date of the bill.", bill=self.display_name))

    def _vinsetra_approval_matched(self):
        self.ensure_one()
        return bool(self.line_ids.matched_debit_ids or self.line_ids.matched_credit_ids or self.matched_payment_ids)

    # ---- the approval

    def action_vinsetra_approve_payment(self):
        self._vinsetra_approval_give()
        return True

    def _vinsetra_approval_barred(self, user):
        """Why this user, named as the approver, may not approve this bill; an empty text when they may."""
        self.ensure_one()
        again = self.env._(
            "so another person must approve its payment. Somebody else can reset the bill to draft and post it again, or an "
            "administrator names another approver")
        if not self.vinsetra_posted_by_id:
            return self.env._(
                "nobody is recorded as the person who posted it: reset the bill to draft and post it again, then somebody else "
                "can approve its payment")
        if user == self.vinsetra_posted_by_id:
            return self.env._("%(user)s posted it, %(again)s", user=user.name, again=again)
        if user in self.vinsetra_changed_by_ids:
            return self.env._("%(user)s changed it after it was posted, %(again)s", user=user.name, again=again)
        if self.company_id not in user.company_ids:
            return self.env._(
                "%(user)s is the approver, but does not have %(company)s among the allowed companies; an administrator "
                "adds it to the user", user=user.name, company=self.company_id.name)
        if not self.with_user(user).with_context(allowed_company_ids=user.company_ids.ids).has_access("read"):
            return self.env._(
                "%(user)s is the approver, but has no access to vendor bills; an administrator gives it to the user, or "
                "names another approver", user=user.name)
        return ""

    def _vinsetra_approval_give(self, keep=None):
        """The current user approves the payment of these bills. `keep`: requests being marked done, which Odoo archives
        itself."""
        self.check_access("read")
        user = self.env.user
        shown = self.env.context.get("vinsetra_approval_shown")
        for move in self.sudo():
            if not move._vinsetra_approval_waits():
                raise UserError(self.env._("Bill %(bill)s does not wait for a payment approval.", bill=move.display_name))
            if user != move._vinsetra_approval_approver():
                raise AccessError(self.env._(
                    "Only %(approver)s approves the payments of %(company)s.",
                    approver=move._vinsetra_approval_approver_name(), company=move._vinsetra_approval_rules().name,
                ))
            barred = move._vinsetra_approval_barred(user)
            if barred:
                raise AccessError("%s: %s." % (move.display_name, barred))
            if shown and shown != move._vinsetra_approval_given_key():
                raise UserError(self.env._(
                    "Bill %(bill)s changed after you opened it: reload the page and look at it again.",
                    bill=move.display_name))
        for move in self.sudo():
            stamping(move).write({
                "vinsetra_approved_by_id": user.id,
                "vinsetra_approved_at": fields.Datetime.now(),
                "vinsetra_approved_key": move._vinsetra_approval_given_key(),
            })
            move._message_log(author_id=user.partner_id.id, body=self.env._(
                "Payment approved by %(user)s: %(amount)s to %(supplier)s",  # no full stop: a name may end with one ("Ltd.")
                user=user.name, supplier=move.commercial_partner_id.display_name,
                amount=formatLang(self.env, move._vinsetra_approval_amount(), currency_obj=move.company_currency_id),
            ))
        self.sudo()._vinsetra_approval_sync_requests(keep=keep)

    # ---- the requests

    def _vinsetra_approval_sync_requests(self, keep=None):
        """One request on each waiting bill, for the approver when that person may approve it; none on the others."""
        kind = self.env.ref(APPROVE_TYPE, raise_if_not_found=False)
        if not kind or not self:
            return
        # A context of our own: no default_ key of the caller's reaches the request, and the approver gets no message.
        context = {"lang": self.env.context.get("lang"), "tz": self.env.context.get("tz"),
                   "mail_activity_quick_update": True}
        Activity = stamping(self.env["mail.activity"].sudo().with_context(context))
        Followers = self.env["mail.followers"].sudo()
        keep = keep or self.env["mail.activity"]
        found = Activity.search([
            ("res_model", "=", "account.move"), ("res_id", "in", self.ids), ("activity_type_id", "=", kind.id),
        ])
        by_bill = found.grouped("res_id")  # read once: the loop deletes some of them
        model_id = self.env["ir.model"]._get_id("account.move")
        today = fields.Date.context_today(self)
        for move in self.sudo():
            requests = by_bill.get(move.id, Activity)
            done_now = keep.filtered(lambda activity: activity.res_id == move.id)
            requests -= done_now
            approver = move._vinsetra_approval_approver()
            if (move._vinsetra_approval_waits() and approver and not move._vinsetra_approval_barred(approver)
                    and not done_now):
                mine = requests.filtered(lambda activity: activity.user_id == approver)[:1]
                (requests - mine).unlink()
                if mine:
                    continue
                followers = Followers.search([("res_model", "=", "account.move"), ("res_id", "=", move.id)]).partner_id
                Activity.create({
                    "activity_type_id": kind.id,
                    "res_model_id": model_id,
                    "res_id": move.id,
                    "user_id": approver.id,
                    "summary": kind.summary or kind.name,
                    # Not the bill's due date: until that day the approver's clock would not count the request.
                    "date_deadline": today,
                })
                # Odoo makes the approver a follower of the bill (mail_activity.py, `create`), who would then get every
                # message on it.
                added = Followers.search([("res_model", "=", "account.move"), ("res_id", "=", move.id)]).partner_id
                if added - followers:
                    move.message_unsubscribe(partner_ids=(added - followers).ids)
            elif requests:
                requests.unlink()

    # ---- the screen

    def _vinsetra_approval_banner(self, waits, holding):
        """The banner of a held bill; self is a sudo record."""
        self.ensure_one()
        approver = self._vinsetra_approval_approver()
        supplier = self.commercial_partner_id.display_name or self.env._("no named supplier")
        if not waits:
            return self.env._(
                "Payments to %(supplier)s are held %(until)s.", supplier=supplier, until=holding._vinsetra_approval_until())
        if self.vinsetra_judged_key != self._vinsetra_approval_bill_key():
            why = self.env._("The bill changed after it was posted")
        elif self.vinsetra_approved_key:
            why = self.env._("The bill's supplier or bank account changed after %(user)s approved its payment",
                             user=self.vinsetra_approved_by_id.name)
        elif self.company_currency_id.compare_amounts(
                self.vinsetra_judged_total, self._vinsetra_approval_rules().vinsetra_approval_limit) <= 0:
            why = self.env._(
                "The bills of %(supplier)s came to %(total)s in 30 days when this bill was posted, above the limit of that "
                "time",
                supplier=supplier,
                total=formatLang(self.env, self.vinsetra_judged_total, currency_obj=self.company_currency_id))
        else:
            why = self.env._(
                "The bills of %(supplier)s come to %(total)s in 30 days, above the limit of %(limit)s",
                supplier=supplier,
                total=formatLang(self.env, self.vinsetra_judged_total, currency_obj=self.company_currency_id),
                limit=formatLang(self.env, self._vinsetra_approval_rules().vinsetra_approval_limit,
                                 currency_obj=self.company_currency_id),
            )
        if approver:
            who = self._vinsetra_approval_barred(approver) or self.env._(
                "this bill can be paid only after %(approver)s approves the payment", approver=approver.name)
        else:
            who = self._vinsetra_approval_nobody()
        return "%s: %s." % (why, who)

    @api.depends(
        "state", "payment_state", "move_type", "partner_id", "invoice_date", "amount_total_signed", "partner_bank_id",
        "company_id", "vinsetra_judged_key", "vinsetra_approval_needed", "vinsetra_approved_key",
        "vinsetra_posted_by_id", "vinsetra_changed_by_ids",
    )
    @api.depends_context("uid")
    def _compute_vinsetra_approval(self):
        user = self.env.user
        for move in self:
            record = move._origin.sudo()
            waits = bool(record) and record._vinsetra_approval_waits()
            holding = record.browse()
            if (record and record.state == "posted" and record.move_type in JUDGED_TYPES
                    and record._vinsetra_approval_open()):
                holding = self._vinsetra_approval_waiting_for(record.company_id, record._vinsetra_approval_suppliers())
                if waits:
                    holding |= record  # a purchase receipt with no supplier holds nobody but itself
            can_approve = (
                waits and user == record._vinsetra_approval_approver() and not record._vinsetra_approval_barred(user))
            move.vinsetra_payment_waiting = waits
            move.vinsetra_payment_held = bool(holding)
            move.vinsetra_can_approve = can_approve
            move.vinsetra_approval_note = record._vinsetra_approval_banner(waits, holding) if holding else False
            move.vinsetra_approval_shown = record._vinsetra_approval_given_key() if can_approve else False

    def _search_vinsetra_payment_waiting(self, operator, value):
        if operator != "in":
            return NotImplemented
        assert list(value) == [True]
        return [("id", "in", self._vinsetra_approval_search_waiting([]).ids)]

    # ---- the writes

    def _compute_amount(self):
        # After a tax amount is corrected on the form Odoo calls this itself (account/models/account_move.py,
        # `_inverse_tax_totals`), not as the computation of a field, and then each amount it sets is a write by the user.
        return super(AccountMove, self.with_context(**{COMPUTE_KEY: COMPUTING}))._compute_amount()

    @api.model_create_multi
    def create(self, vals_list):
        if not stamped(self.env):
            for vals in vals_list:
                self.browse()._vinsetra_approval_check_values(vals)
            # Set here, so that a default_ key of the caller's context does not fill them.
            vals_list = [dict(vals, **dict.fromkeys(STORED, False)) for vals in vals_list]
        # A bill is judged when it is posted, so it is always made as a draft.
        moves = super().create([{"state": "draft", **vals} for vals in vals_list])
        for move in moves.sudo():
            # Odoo computes the rest of what is typed here again when the document is posted.
            if not self.env.su and move.move_type in (*JUDGED_TYPES, CREDIT_NOTE) and move.payment_state == LEGACY:
                move.with_env(self.env)._vinsetra_approval_refuse_computed()
        for bill in moves.sudo().filtered(lambda move: move.move_type in JUDGED_TYPES and move.matched_payment_ids):
            bill._vinsetra_approval_check_payments(bill.matched_payment_ids)
        return moves

    def _vinsetra_approval_author(self):
        """The person who stands for a posting by the superuser: the last person who wrote the bill or a line of it, else the
        one who made it, else, for the copy Odoo makes of a recurring bill as the superuser (`_copy_recurring_entries`), the
        person behind the bill it copies."""
        self.ensure_one()
        move = self.sudo()
        origin = move.auto_post_origin_id if move.auto_post_origin_id != move else move.browse()
        # A line added to a draft need not write the bill (`skip_invoice_sync`).
        written = sorted((move, *move.line_ids), key=lambda record: record.write_date, reverse=True)
        for user in (*(record.write_uid for record in written), move.create_uid, origin.vinsetra_posted_by_id,
                     origin.write_uid, origin.create_uid):
            if user and user.id != SUPERUSER_ID:
                return user
        return move.write_uid

    def _post(self, soft=True):
        # Odoo's posting writes the bill as the superuser before it writes the state: the date moved out of a locked
        # period, the link to the first bill of a recurring series (`_post`, `_copy_recurring_entries`). The person behind
        # each bill is taken first.
        if self.env.uid == SUPERUSER_ID and not isinstance(self.env.context.get(POSTERS_KEY), Posters):
            posters = Posters({move.id: move._vinsetra_approval_author() for move in self})
            return super(AccountMove, self.with_context(**{POSTERS_KEY: posters}))._post(soft=soft)
        return super()._post(soft=soft)

    def write(self, vals):
        if stamped(self.env) or not vals:
            return super().write(vals)
        self._vinsetra_approval_check_values(vals)
        newly = left = self.browse()
        if "state" in vals:
            if vals["state"] == "posted":
                newly = self.filtered(lambda move: move.state != "posted")
            else:
                left = self.filtered(lambda move: move.state == "posted")
        # The scheduled action posts as the superuser: the poster is the person behind the bill.
        posters = {}
        if newly and self.env.uid == SUPERUSER_ID:
            given = self.env.context.get(POSTERS_KEY)
            posters = {move.id: (given.get(move.id) if isinstance(given, Posters) else None)
                       or move._vinsetra_approval_author() for move in newly}
        linked = {move.id: move.sudo().matched_payment_ids for move in self} if "matched_payment_ids" in vals else None
        if self._vinsetra_approval_may_change(vals):
            with self._vinsetra_approval_watch() as context:
                result = super(AccountMove, self.with_context(**context)).write(vals)
        else:
            result = super().write(vals)
        if vals.get("payment_state") == "paid" and not self.env.su:
            # What a form says of a draft whose match it does not see (`_vinsetra_approval_typed`).
            self.env.add_to_compute(self._fields["payment_state"], self.filtered(lambda move: move.state == "draft"))
        if newly:
            newly._vinsetra_approval_judge(posters)
            newly._vinsetra_approval_settles()._vinsetra_approval_sync_requests()
        if left:
            left._vinsetra_approval_forget()
        # The entry of a payment, posted or taken back by itself (account_payment.py, `_vinsetra_approval_left`).
        newly.sudo().payment_ids._vinsetra_approval_stamp()
        left.sudo().payment_ids._vinsetra_approval_record()
        if linked is not None:
            for move in self.sudo():
                move._vinsetra_approval_check_payments(move.matched_payment_ids - linked[move.id])
        return result

    def unlink(self):
        # An entry can be deleted while its payment stays: the database then empties the payment's `move_id` with no write of
        # the payment. Only a payment that is not sent itself left draft by its entry alone. A sent one is not read after its
        # entry is gone: Odoo deletes the entry first when the payment is deleted (account/models/account_payment.py,
        # `unlink`), and refuses a sent payment without an entry as soon as its state is computed again (`_check_move_id`).
        payments = self.sudo().payment_ids.filtered(lambda payment: payment.state not in SENT)
        result = super().unlink()
        payments.exists()._vinsetra_approval_record()
        return result

    # ---- the payments of a bill

    def _vinsetra_approval_check_money(self, entry):
        """Refuses to match an entry, or to link a payment, that is not a credit note with this bill: while the limit is on,
        the bill is judged first (a draft can be paid from the list of bills, account/models/account_move.py,
        `action_force_register_payment`), and then it does not wait."""
        self.ensure_one()
        if self.state != "posted" and self.move_type in JUDGED_TYPES and self._vinsetra_approval_limit_on():
            raise ValidationError(self.env._(
                "%(entry)s cannot be matched with bill %(bill)s before the bill is posted: a payment approval limit is set, "
                "so Odoo first adds up what is owed to the supplier. Post the bill, then pay it.",
                entry=entry.display_name, bill=self.display_name))
        if self._vinsetra_approval_lacking():  # settled or not: a credit note that settles it can be taken back
            if not self._vinsetra_approval_open():
                raise ValidationError(self.env._(
                    "%(entry)s cannot be matched with bill %(bill)s: the bill is settled and lacks the payment approval of "
                    "%(approver)s. Remove its match first (Unreconcile): the bill then waits for the approval, and can be "
                    "matched again after it.",
                    entry=entry.display_name, bill=self.display_name, approver=self._vinsetra_approval_approver_name()))
            if entry._name == self._name and entry.move_type == CREDIT_NOTE and money_lines(entry.line_ids):
                raise ValidationError(self.env._(
                    "%(note)s books money on %(account)s, so it cannot be matched with bill %(bill)s: the bill waits for the "
                    "payment approval of %(approver)s.",
                    note=entry.display_name, account=money_lines(entry.line_ids)[:1].account_id.display_name,
                    bill=self.display_name, approver=self._vinsetra_approval_approver_name()))
            raise ValidationError(self.env._(
                "%(entry)s cannot be matched with bill %(bill)s: the bill waits for the payment approval of %(approver)s.",
                entry=entry.display_name, bill=self.display_name, approver=self._vinsetra_approval_approver_name()))

    def _vinsetra_approval_check_payments(self, payments, matching=False):
        """A payment sent out and linked to or matched with these bills: none with a bill that is not posted or lacks its
        approval; while the limit is on, only a payment to the bill's supplier, or the bills of one supplier could be entered
        under other names, and with a bill approved for one bank account only a payment to that account. `matching`: the
        payment is asked about at the match itself, whatever its state and payee are at that moment."""
        sent = payments.sudo().filtered(lambda payment: (
            payment._vinsetra_approval_pays_out() if matching else payment._vinsetra_approval_sent_out()))
        if not sent:
            return
        for bill in self.sudo():
            bill._vinsetra_approval_check_money(sent[0])
            if not bill._vinsetra_approval_limit_on():
                continue
            suppliers = bill._vinsetra_approval_suppliers()  # none on a purchase receipt with no supplier
            other = sent.filtered(lambda payment: payment.partner_id.commercial_partner_id not in suppliers)
            if other and suppliers and bill.move_type in JUDGED_TYPES:
                raise ValidationError(self.env._(
                    "Payment %(payment)s is held: bill %(bill)s is owed to %(supplier)s, and the payment goes to %(payee)s.",
                    payment=other[0].display_name, bill=bill.display_name, supplier=suppliers[0].display_name,
                    payee=other[0].partner_id.display_name or self.env._("nobody named")))
            bank = bill.partner_bank_id
            if not bank or not bill.vinsetra_approved_key or bill.vinsetra_approved_key != bill._vinsetra_approval_given_key():
                continue
            wrong = sent.filtered(lambda payment: payment.partner_bank_id != bank)
            if wrong:
                raise ValidationError(self.env._(
                    "Payment %(payment)s to %(account)s is held: %(approver)s approved the payment of bill %(bill)s to "
                    "%(approved)s.",
                    payment=wrong[0].display_name, account=wrong[0].partner_bank_id.acc_number or self.env._("no account"),
                    approver=bill.vinsetra_approved_by_id.name, bill=bill.display_name, approved=bank.acc_number,
                ))
