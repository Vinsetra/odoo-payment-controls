"""The payment guard and the rule of two people, each checked as the narrowest user who does the step.

The roles are those of a small company: the Accountant pays, Purchasing keeps the supplier records, the Owner trusts bank
accounts, and an administrator holds Settings. The test's own env is Odoo's accountman, who holds Settings
(account/tests/common.py, `get_default_groups`): it sets the scene and is never the user under test.
"""

from contextlib import contextmanager, suppress
from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.vinsetra_account_bank_guard import post_init_hook
from odoo.addons.vinsetra_account_bank_guard.models.res_partner_bank import UNTRUST_KEY
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged
from odoo.tools import config

ROLES = {
    "accountant": "base.group_user,account.group_account_invoice",
    "purchasing": "base.group_user,account.group_account_invoice,purchase.group_purchase_user,"
                  "vinsetra_account_bank_guard.group_supplier_records",
    # The narrowest buyer who enters accounts: no right of Invoicing.
    "records": "base.group_user,purchase.group_purchase_user,vinsetra_account_bank_guard.group_supplier_records",
    # Purchase alone, without "Supplier records".
    "buyer": "base.group_user,purchase.group_purchase_user",
    # Odoo's own administrator of Purchase, who enters accounts too and approves an order of any amount.
    "purchase_admin": "base.group_user,purchase.group_purchase_manager",
    "owner": "base.group_user,base.group_partner_manager,account.group_account_manager,"
             "account.group_validate_bank_account,purchase.group_purchase_manager",
    # A second person with the Owner's rights, to trust what the Owner entered.
    "owner_two": "base.group_user,base.group_partner_manager,account.group_account_manager,"
                 "account.group_validate_bank_account",
    "admin": "base.group_user,base.group_system,account.group_account_manager",
    # "Contact / Creation" with Invoicing: enters accounts, merges contacts and pays, and trusts nothing.
    "contacts": "base.group_user,base.group_partner_manager,account.group_account_invoice",
}
NOT_TRUSTED = "is not trusted"
NO_ACCOUNT = "choose the bank account of"
NO_PAYEE = "names no payee"
DELETED = "was deleted or archived"
NOT_THE_PAYEES = "belongs to"
TWO_PEOPLE = "so another person must trust it"
LOCKED = "un-trust it before you change its holder"
OUTSIDE_ONLY = "You may enter or change only the bank accounts of outside contacts"
BY_HAND = "it cannot be set by hand"
BY_HAND_SENT = "the recipient a payment was sent to; it cannot be set by hand"
KEEPS = "enter the new details as a new bank account"
STAYS_BANK = "A journal with entries or payments keeps its kind"
MOVES_OUTSIDE_ONLY = "You may move only outside contacts from one company to another"
METHODS = "changes the accounts of a journal's payment methods"
OWN_COMPANY = "only an administrator merges its contact with another"
DERIVED = "Odoo sets a contact's commercial entity itself, from its company"
SENT = ("in_process", "paid")


@tagged("post_install", "-at_install")
class TestBankGuard(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.company_data["company"]
        cls.company = company
        cls.users = {
            role: new_test_user(cls.env, login=f"guard_{role}", groups=groups, company_id=company.id,
                                company_ids=[Command.set(company.ids)])
            for role, groups in ROLES.items()
        }
        Partner, Bank = cls.env["res.partner"], cls.env["res.partner.bank"]
        cls.supplier = Partner.create({"name": "Harrow Rotors", "supplier_rank": 1})
        cls.other_supplier = Partner.create({"name": "Lumsden Cells", "supplier_rank": 1})
        cls.dealer = Partner.create({"name": "Northfield Dealer", "customer_rank": 1})
        # Entered and trusted in one step by an administrator, whom the rule of two people does not bind.
        cls.trusted = Bank.create({"acc_number": "GB00 HARR 0001", "partner_id": cls.supplier.id, "allow_out_payment": True})
        cls.other_trusted = Bank.create({"acc_number": "GB00 LUMS 0001", "partner_id": cls.other_supplier.id,
                                         "allow_out_payment": True})
        cls.untrusted = Bank.create({"acc_number": "GB00 HARR 0002", "partner_id": cls.supplier.id})
        cls.dealer_untrusted = Bank.create({"acc_number": "GB00 NORT 0001", "partner_id": cls.dealer.id})
        cls.company_account = Bank.create({"acc_number": "GB00 OWN0 0001", "partner_id": company.partner_id.id})
        cls.bank_journal = cls.company_data["default_journal_bank"]
        cls.cash_journal = cls.company_data["default_journal_cash"]

    def setUp(self):
        super().setUp()
        self.assertTrue(self.trusted.allow_out_payment and self.other_trusted.allow_out_payment, "the scene: trusted")
        self.assertFalse(self.untrusted.allow_out_payment, "the scene: untrusted")

    # ---- helpers

    def who(self, role):
        return self.users[role]

    @contextmanager
    def refused(self, exception, text):
        """Odoo's assertRaises, which rolls the refused call back to a savepoint (odoo/tests/common.py, _assertRaises), and
        the message. assertRaisesRegex is unittest's own and has no savepoint: what the call wrote before it was refused
        would stay for the rest of the test."""
        with self.assertRaises(exception) as caught:
            yield
        self.assertIn(text, str(caught.exception))

    def payment(self, role, account, partner=None, journal=None, payment_type="outbound", partner_type="supplier", **vals):
        return self.env["account.payment"].with_user(self.who(role)).create({
            "payment_type": payment_type,
            "partner_type": partner_type,
            "partner_id": (partner or self.supplier).id,
            "amount": 100.0,
            "journal_id": (journal or self.bank_journal).id,
            "partner_bank_id": account.id if account else False,
            **vals,
        })

    def bill(self, account):
        bill = self._create_invoice(move_type="in_invoice", partner_id=self.supplier.id, partner_bank_id=account.id,
                                    invoice_line_ids=[self._prepare_invoice_line(price_unit=100.0)])
        bill.action_post()
        return bill

    def register(self, role, bill):
        wizard = self.env["account.payment.register"].with_user(self.who(role)).with_context(
            active_model="account.move", active_ids=bill.ids).create({"journal_id": self.bank_journal.id})
        return wizard._create_payments()

    def enter(self, role, number, partner=None, **vals):
        return self.env["res.partner.bank"].with_user(self.who(role)).create(
            {"acc_number": number, "partner_id": (partner or self.supplier).id, **vals})

    def own_lines(self, amount, bank_side):
        """The lines of a payment made with its own `line_ids` (account/models/account_payment.py, `create`): the bank's
        account on one side, the payable on the other; a negative `bank_side` takes money out of the bank."""
        payable = self.company_data["default_account_payable"]
        return [
            Command.create({"name": "bank", "account_id": self.bank_journal.default_account_id.id,
                            "balance": bank_side * amount, "partner_id": self.supplier.id}),
            Command.create({"name": "payable", "account_id": payable.id, "balance": -bank_side * amount,
                            "partner_id": self.supplier.id}),
        ]

    def turn_round(self, role, payment):
        """Reverses the lines of a payment's draft entry, as one call of its own."""
        payment.move_id.with_user(self.who(role)).write({"line_ids": [
            Command.update(line.id, {"balance": -line.balance}) for line in payment.move_id.line_ids]})
        self.env.flush_all()

    def merge(self, role, partners, dst):
        """The wizard Merge, as `role`; the cache is emptied after it, for the merge writes by SQL."""
        self.env["base.partner.merge.automatic.wizard"].with_user(self.who(role)).create({
            "partner_ids": [Command.set(partners.ids)], "dst_partner_id": dst.id}).action_merge()
        self.env.invalidate_all()

    # ---- the payment guard

    def test_a_payment_to_the_payees_trusted_account_is_sent(self):
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.assertIn(payment.state, SENT)

    def test_a_payment_to_an_untrusted_account_is_refused(self):
        payment = self.payment("accountant", self.untrusted)
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()
        self.assertEqual(payment.state, "draft")
        self.assertFalse(payment.move_id, "the journal entry made on the way is rolled back")

    def test_a_payment_without_an_account_is_refused(self):
        payment = self.payment("accountant", None)
        with self.refused(ValidationError, NO_ACCOUNT):
            payment.action_post()

    def test_a_payment_to_another_partners_account_is_refused(self):
        payment = self.payment("accountant", self.other_trusted)
        with self.refused(ValidationError, NOT_THE_PAYEES):
            payment.action_post()

    def test_register_payment_pays_a_trusted_account_and_refuses_an_untrusted_one(self):
        paid = self.bill(self.trusted)
        payments = self.register("accountant", paid)
        self.assertTrue(payments and all(p.state in SENT for p in payments))
        refused = self.bill(self.untrusted)
        with self.refused(ValidationError, NOT_TRUSTED):
            self.register("accountant", refused)
        self.assertIn(refused.payment_state, ("not_paid", "partial", False), "nothing was paid")
        self.assertFalse(self.env["account.payment"].search([("partner_bank_id", "=", self.untrusted.id)]))

    def test_the_administrator_and_superuser_code_are_held_too(self):
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("admin", self.untrusted).action_post()
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", self.untrusted).sudo().action_post()
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", self.untrusted).sudo().write({"state": "paid"})

    def test_a_sent_payment_cannot_be_moved_to_another_account(self):
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.sudo().write({"partner_bank_id": self.untrusted.id})
        # A new payee alone takes that payee's own account with it (`partner_bank_id` is computed from the partner),
        # so the payee and the old account are changed together.
        with self.refused(ValidationError, NOT_THE_PAYEES):
            payment.sudo().write({"partner_id": self.other_supplier.id, "partner_bank_id": self.trusted.id})

    def test_a_sent_payment_given_another_account_by_its_company_is_judged_on_the_way_back(self):
        # A write of the payment's company makes Odoo offer the payee's accounts again and put one of them in place of an
        # archived one (account/models/account_payment.py, `_compute_partner_bank_id`): the payment names the second account,
        # the number of the first is changed meanwhile, and the payment is put back on it.
        owner = self.who("owner")
        supplier = self.env["res.partner"].create({"name": "Two Trusted Accounts"})
        first, second = (self.enter("purchasing", number, partner=supplier) for number in ("GB00 TWOX 0001", "GB00 TWOX 0002"))
        (first | second).with_user(owner).write({"allow_out_payment": True})
        payment = self.payment("owner", first, partner=supplier)
        payment.action_post()
        first.with_user(owner).write({"active": False})
        self.env.flush_all()
        self.env.invalidate_all()
        payment.write({"company_id": self.company.id})
        self.assertEqual(payment.partner_bank_id, second, "the scene: Odoo has put the other account in")
        first.with_user(owner).write({"allow_out_payment": False, "acc_number": "GB00 EVIL 0001"})
        first.with_user(owner).write({"active": True})
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.write({"partner_bank_id": first.id})

    def test_a_sent_payment_is_judged_again_when_its_amount_changes(self):
        with_lines = self.env["account.payment"].with_user(self.who("accountant")).create({
            "payment_type": "outbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 1.0,
            "journal_id": self.bank_journal.id, "partner_bank_id": self.trusted.id, "line_ids": self.own_lines(1.0, -1)})
        posted = self.payment("accountant", self.trusted)
        posted.action_post()
        self.trusted.with_user(self.who("owner")).write({"allow_out_payment": False})
        for payment in (with_lines, posted):
            with self.refused(ValidationError, NOT_TRUSTED):
                payment.write({"amount": 90000.0})
            payment.write({"memo": "Rotors, March"})
        self.trusted.with_user(self.who("owner")).write({"allow_out_payment": True})
        with_lines.write({"amount": 2.0})
        self.assertEqual(with_lines.amount, 2.0)

    def test_a_payment_counts_as_sent_while_its_entry_is_posted(self):
        # The draft entry of a payment has a Post button of its own (account/views/account_move_views.xml).
        accountant = self.who("accountant")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        payment.action_draft()
        payment.write({"partner_bank_id": self.untrusted.id})
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.move_id.with_user(accountant).action_post()
        self.assertEqual(payment.move_id.state, "draft")
        # The state of a sent payment can be written back while its entry stays posted: its account stays as it was.
        for state in ("draft", "canceled", "rejected"):
            with self.subTest(state=state):
                payment = self.payment("accountant", self.trusted)
                payment.action_post()
                payment.write({"state": state})
                self.assertEqual(payment.move_id.state, "posted", "the scene: the entry stays")
                with self.refused(ValidationError, NOT_TRUSTED):
                    payment.write({"partner_bank_id": self.untrusted.id})
                with self.refused(UserError, KEEPS):
                    self.trusted.with_user(self.who("owner")).write(
                        {"allow_out_payment": False, "acc_number": "GB00 HARR 0022"})
                # Reset to Draft takes the entry back too, and the payment is free again.
                payment.action_draft()
                self.assertFalse(payment.vinsetra_sent_to)
                payment.write({"partner_bank_id": self.untrusted.id})

    def test_a_payment_is_judged_again_after_its_posted_entry_is_deleted(self):
        # Code that runs with all rights deletes the entry, and the payments stay.
        accountant, purchasing = self.who("accountant"), self.who("purchasing")
        first, second = self.payment("accountant", self.trusted), self.payment("purchasing", self.trusted)
        for payment in (first, second):
            payment.action_post()
            payment.write({"state": "draft"})
            self.assertTrue(payment.vinsetra_sent_to, "the scene: the entry is posted, so the payment counts as sent")
            payment.move_id.sudo().with_context(force_delete=True).unlink()
            self.assertFalse(payment.move_id, "the scene: the entry is gone")
            self.assertFalse(payment.vinsetra_sent_to)
        # Then the account gets another number and one of the payments another amount.
        account = self.trusted.with_user(purchasing)
        account.write({"active": False})
        account.write({"active": True})
        account.write({"acc_number": "GB00 HARR 0099"})
        second.write({"amount": 90000.0})
        for payment, user in ((first, accountant), (second, purchasing)):
            with self.refused(ValidationError, NOT_TRUSTED):
                payment.with_user(user).action_post()

    def test_a_payment_is_deleted_as_in_odoo(self):
        # Odoo deletes the entry first, then the payment (account/models/account_payment.py, `unlink`).
        accountant = self.who("accountant")
        for how, before in (
                ("sent", lambda payment: None),
                ("sent, its entry in draft", lambda payment: payment.move_id.button_draft()),
                ("in draft, its entry posted", lambda payment: payment.write({"state": "draft"})),
                ("reset to draft", lambda payment: payment.action_draft())):
            with self.subTest(how=how):
                payment = self.payment("accountant", self.trusted)
                payment.action_post()
                before(payment)
                entry = payment.move_id
                payment.with_user(accountant).unlink()
                self.env.flush_all()
                self.assertFalse(payment.exists() or entry.exists())

    def test_a_sent_payment_is_judged_again_when_its_journal_changes_its_currency(self):
        Journal, euro = self.env["account.journal"], self.setup_other_currency("EUR")
        in_euro, same = (Journal.create({"name": code, "type": "bank", "code": code, "currency_id": currency})
                         for code, currency in (("BEUR", euro.id), ("BSAM", False)))
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.trusted.with_user(self.who("owner")).write({"allow_out_payment": False})
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.write({"journal_id": in_euro.id})
        payment.write({"journal_id": same.id})
        self.assertEqual((payment.journal_id, payment.currency_id), (same, self.company.currency_id))

    def test_the_companys_own_untrusted_account_asks_for_the_right_not_for_another_person(self):
        own = self.enter("owner", "GB00 OWN0 0010", partner=self.company.partner_id)
        payment = self.payment("owner", own, partner=self.company.partner_id)
        with self.refused(ValidationError, "A person with the right 'Bank / Validate bank account' must trust it first"):
            payment.action_post()
        own.with_user(self.who("owner")).write({"allow_out_payment": True})
        payment.action_post()
        self.assertIn(payment.state, SENT)

    def test_a_deleted_trusted_account_comes_back_untrusted(self):
        # Odoo's Delete archives an account (base/models/res_bank.py, `unlink`) and tells whoever enters its number again to
        # unarchive it (account/models/res_partner_bank.py, `create`).
        payment = self.payment("accountant", self.trusted)
        self.trusted.with_user(self.who("owner")).unlink()
        self.assertFalse(self.trusted.active)
        with self.refused(ValidationError, DELETED):
            payment.action_post()
        self.trusted.with_user(self.who("records")).action_unarchive()
        self.assertTrue(self.trusted.active)
        self.assertFalse(self.trusted.allow_out_payment)
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()
        self.trusted.with_user(self.who("owner")).write({"allow_out_payment": True})
        payment.action_post()
        self.assertIn(payment.state, SENT)
        # The company's own account receives money and follows Odoo: it comes back as it was.
        self.company_account.allow_out_payment = True
        self.company_account.active = False
        self.company_account.with_user(self.who("contacts")).write({"active": True})
        self.assertTrue(self.company_account.allow_out_payment)

    def test_money_moved_to_the_companys_own_account_names_the_company(self):
        # A withdrawal to the cash box has no payee; the message names the way that works.
        self.company_account.allow_out_payment = True
        payment = self.env["account.payment"].with_user(self.who("accountant")).create({
            "payment_type": "outbound", "partner_type": "supplier", "amount": 100.0, "journal_id": self.bank_journal.id})
        with self.refused(ValidationError, NO_PAYEE):
            payment.action_post()
        payment.write({"partner_id": self.company.partner_id.id})
        self.assertEqual(payment.partner_bank_id, self.company_account, "Odoo fills the company's own account in")
        payment.action_post()
        self.assertIn(payment.state, SENT)

    def test_a_customer_refund_is_held_to_the_same_rule(self):
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", self.dealer_untrusted, partner=self.dealer, partner_type="customer").action_post()
        # The partner type is no way round it: the supplier's untrusted account, paid as a "customer refund".
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", self.untrusted, partner_type="customer").action_post()

    def test_cash_and_incoming_payments_are_left_alone(self):
        cash = self.payment("accountant", None, journal=self.cash_journal)
        cash.action_post()
        self.assertIn(cash.state, SENT)
        incoming = self.payment("accountant", None, partner=self.dealer, payment_type="inbound", partner_type="customer")
        incoming.action_post()
        self.assertIn(incoming.state, SENT)

    def test_an_incoming_payment_whose_lines_credit_the_bank_is_money_out(self):
        accountant = self.who("accountant")
        Payment = self.env["account.payment"].with_user(accountant)
        values = {"payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id,
                  "amount": 100.0, "journal_id": self.bank_journal.id, "partner_bank_id": False}
        # Its own lines take the money out: refused when it is made, whatever its type says.
        with self.refused(ValidationError, NO_ACCOUNT):
            Payment.create(dict(values, line_ids=self.own_lines(100.0, -1)))
        # Money in when made, its draft entry turned round afterwards: the payment's state is recomputed from the lines
        # (account/models/account_payment.py, `_compute_state`), and the check runs on that recompute, when the change is saved.
        payment = Payment.create(dict(values, line_ids=self.own_lines(100.0, 1)))
        self.assertEqual((payment.state, payment.move_id.state), ("in_process", "draft"))
        with self.refused(ValidationError, NO_ACCOUNT):
            payment.move_id.with_user(accountant).write({"line_ids": [
                Command.update(line.id, {"balance": -line.balance}) for line in payment.move_id.line_ids
            ]})
        self.assertGreater(sum(payment._seek_for_lines()[0].mapped("balance")), 0, "the lines are as they were")

    def test_the_account_of_a_payment_that_left_draft_keeps_what_the_bank_reads(self):
        owner, purchasing = self.who("owner"), self.who("purchasing")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.assertEqual(payment.state, "in_process")
        with self.refused(UserError, KEEPS):
            self.trusted.with_user(owner).write({"allow_out_payment": False, "acc_number": "GB00 EVIL 0110"})
        # Superuser code too, even when it names the account's people itself.
        with self.refused(UserError, KEEPS):
            self.trusted.sudo().write({"clearing_number": "99-99-99", "vinsetra_entered_by_id": owner.id})
        self.assertEqual((self.trusted.acc_number, self.trusted.clearing_number), ("GB00 HARR 0001", False))
        # Un-trusting alone changes nothing at the bank, and a payment set back to draft frees the account.
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        payment.action_draft()
        self.trusted.with_user(owner).write({"acc_number": "GB00 HARR 0111"})
        self.assertEqual(self.trusted.vinsetra_editor_ids, owner)
        # Register Payment marks a payment paid at once in Community, before anybody sent it at the bank.
        account = self.enter("purchasing", "GB00 HARR 0030")
        account.with_user(owner).write({"allow_out_payment": True})
        paid = self.register("accountant", self.bill(account))
        self.assertEqual(paid.state, "paid")
        account.with_user(owner).write({"allow_out_payment": False})
        with self.refused(UserError, KEEPS):
            account.with_user(purchasing).write({"acc_number": "GB00 EVIL 0301"})
        self.assertEqual(account.acc_number, "GB00 HARR 0030")
        # The partner is not what the bank reads: Purchasing may still put the account under the right contact.
        account.with_user(purchasing).write({"partner_id": self.dealer.id})
        self.assertEqual(account.partner_id, self.dealer)

    def test_a_wrong_detail_of_a_paid_account_is_put_right_in_a_new_account(self):
        # Odoo keeps one account of a number per contact (base/models/res_bank.py, `_unique_number`), and the paid account
        # keeps its details: it steps aside to another contact, and the number is entered anew.
        owner, purchasing = self.who("owner"), self.who("purchasing")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        aside = self.env["res.partner"].with_user(purchasing).create({"name": "Old details", "parent_id": self.supplier.id})
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        holder = self.trusted.acc_holder_name
        with Form(self.trusted.with_user(owner)) as form:  # it fills in the name of the new contact and sends both
            form.partner_id = aside
        self.assertEqual((self.trusted.partner_id, self.trusted.acc_holder_name), (aside, holder))
        namesake = self.env["res.partner"].create({"name": holder})
        self.trusted.with_user(owner).write({"partner_id": namesake.id, "acc_holder_name": holder})
        with self.refused(UserError, KEEPS):
            self.trusted.with_user(owner).write({"partner_id": aside.id, "acc_holder_name": "Somebody Else"})
        self.trusted.with_user(purchasing).write({"partner_id": aside.id, "active": False})
        right = self.enter("purchasing", "GB00 HARR 0001", clearing_number="20-00-00")
        right.with_user(owner).write({"allow_out_payment": True})
        self.payment("accountant", right).action_post()
        self.assertEqual((payment.partner_bank_id, self.trusted.clearing_number), (self.trusted, False))
        payment.with_user(self.who("accountant")).action_validate()
        self.assertEqual(payment.state, "paid")

    def test_a_sent_payment_does_not_answer_for_what_its_account_became(self):
        # Odoo marks a payment in process paid when its entry is matched, and back (account/models/account_payment.py,
        # `_compute_state`), and the Accountant may mark it paid (`action_validate`). That sends nothing: the payment is not
        # refused for an account un-trusted, or put under another contact, after it left draft.
        owner, purchasing, accountant = self.who("owner"), self.who("purchasing"), self.who("accountant")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.assertEqual(payment.state, "in_process")
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        self.env.add_to_compute(payment._fields["state"], payment)
        self.assertIn(payment.state, SENT, "the recompute, which runs the constraint, goes through")
        payment.with_user(accountant).action_validate()
        self.assertEqual(payment.state, "paid")
        account = self.enter("purchasing", "GB00 HARR 0031")
        account.with_user(owner).write({"allow_out_payment": True})
        moved = self.payment("accountant", account)
        moved.action_post()
        account.with_user(owner).write({"allow_out_payment": False})
        account.with_user(purchasing).write({"partner_id": self.dealer.id})
        moved.with_user(accountant).action_validate()
        self.assertEqual(moved.state, "paid")
        # Set back to draft, a payment forgets the recipient it was sent to: posted again, it is judged again.
        payment.action_draft()
        self.assertFalse(payment.vinsetra_sent_to)
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()
        # A new account or payee on a payment that left draft is judged too, as before.
        sent = self.payment("accountant", self.other_trusted, partner=self.other_supplier)
        sent.action_post()
        with self.refused(ValidationError, NOT_THE_PAYEES):
            sent.sudo().write({"partner_id": self.supplier.id, "partner_bank_id": self.other_trusted.id})

    def test_the_recipient_a_payment_was_sent_to_cannot_be_set_by_hand(self):
        forged = "%d,%d" % (self.untrusted.id, self.supplier.id)
        values = {"payment_type": "outbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
                  "journal_id": self.bank_journal.id, "partner_bank_id": self.untrusted.id}
        payment = self.payment("accountant", self.untrusted)
        with self.refused(UserError, BY_HAND_SENT):
            payment.sudo().write({"vinsetra_sent_to": forged})
        with self.refused(UserError, BY_HAND_SENT):
            self.env["account.payment"].sudo().create(dict(values, vinsetra_sent_to=forged))
        # Nor does a default_ key of the caller's context fill it.
        made = self.env["account.payment"].with_user(self.who("accountant")).with_context(
            default_vinsetra_sent_to=forged).create(values)
        self.assertFalse(made.vinsetra_sent_to)
        with self.refused(ValidationError, NOT_TRUSTED):
            made.action_post()
        # Nor where the payment leaves draft in the call that makes it: one made with its own lines is in process when created
        # (account/models/account_payment.py, `create`), so a default_ key there would let it pass as sent to that account.
        with self.refused(ValidationError, NOT_TRUSTED):
            self.env["account.payment"].with_user(self.who("accountant")).with_context(
                default_vinsetra_sent_to=forged).create(dict(values, line_ids=self.own_lines(100.0, -1)))

    def test_an_incoming_payment_that_takes_money_out_keeps_its_account_too(self):
        owner, purchasing = self.who("owner"), self.who("purchasing")
        payment = self.env["account.payment"].with_user(self.who("accountant")).create({
            "payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
            "journal_id": self.bank_journal.id, "partner_bank_id": self.trusted.id, "line_ids": self.own_lines(100.0, -1),
        })
        self.assertIn(payment.state, SENT)
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        with self.refused(UserError, KEEPS):
            self.trusted.with_user(purchasing).write({"acc_number": "GB00 EVIL 0300"})

    def test_an_account_stays_locked_while_a_payment_sent_to_it_has_its_lines_turned_round(self):
        # A payment made with its own lines is in process with a draft entry. Sent to a trusted account, turned round (it
        # then takes no money out), the account given another number, and turned back, it would send the money to a number
        # nobody but its author has seen: the payment names the account, not the number.
        owner = self.who("owner")

        def sent(role, account):
            return self.env["account.payment"].with_user(self.who(role)).create({
                "payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
                "journal_id": self.bank_journal.id, "partner_bank_id": account.id, "line_ids": self.own_lines(100.0, -1)})

        # Purchasing, once a colleague has switched Send Money off, as Odoo asks before any correction.
        payment = sent("purchasing", self.trusted)
        self.turn_round("purchasing", payment)
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        with self.refused(UserError, KEEPS):
            self.trusted.with_user(self.who("purchasing")).write({"acc_number": "GB00 EVIL 1004"})
        # The person who trusts, alone, in one write.
        self.trusted.with_user(self.who("owner_two")).write({"allow_out_payment": True})
        with self.refused(UserError, KEEPS):
            self.trusted.with_user(owner).write({"allow_out_payment": False, "acc_number": "GB00 EVIL 1001"})
        # "Contact / Creation", whose merge un-trusts the account it moves.
        contacts = self.who("contacts")
        payment = self.env["account.payment"].with_user(contacts).create({
            "payment_type": "inbound", "partner_type": "supplier", "partner_id": self.other_supplier.id, "amount": 100.0,
            "journal_id": self.bank_journal.id, "partner_bank_id": self.other_trusted.id,
            "line_ids": self.own_lines(100.0, -1)})
        twin = self.env["res.partner"].with_user(contacts).create({"name": "Lumsden Cells"})
        self.merge("contacts", self.other_supplier | twin, twin)
        self.assertEqual((payment.partner_id, self.other_trusted.allow_out_payment), (twin, False))
        self.turn_round("contacts", payment)
        with self.refused(UserError, KEEPS):
            self.other_trusted.with_user(contacts).write({"acc_number": "GB00 EVIL 1002"})

    def test_lines_that_cancel_out_do_not_hide_money_out(self):
        accountant = self.who("accountant")
        payable = self.company_data["default_account_payable"]
        values = {"payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
                  "journal_id": self.bank_journal.id, "partner_bank_id": self.untrusted.id}

        def line(account, balance, **vals):
            return Command.create({"name": account.name, "account_id": account.id, "balance": balance,
                                   "partner_id": self.supplier.id, **vals})

        # The bank and what the supplier is owed, each balanced by a line of the same kind.
        with self.refused(ValidationError, NOT_TRUSTED):
            self.env["account.payment"].with_user(accountant).create(dict(values, line_ids=[
                line(self.bank_journal.default_account_id, -100.0),
                line(self.inbound_payment_method_line.payment_account_id, 100.0),
                line(payable, 100.0),
                line(self.company_data["default_account_receivable"], -100.0),
            ]))
        # A bank in another currency: lines with an amount in it and nothing in the company's currency, from the bank's own
        # journal and from a cash journal.
        euro = self.setup_other_currency("EUR")
        bank = self.env["account.journal"].create({"name": "Euro bank", "type": "bank", "code": "BNKE", "currency_id": euro.id})
        for journal, payment_type in ((bank, "inbound"), (self.cash_journal, "outbound")):
            with self.subTest(journal=journal.type), self.refused(ValidationError, NOT_TRUSTED):
                self.env["account.payment"].with_user(accountant).create(dict(
                    values, journal_id=journal.id, payment_type=payment_type, currency_id=euro.id, line_ids=[
                        line(bank.default_account_id, 0.0, currency_id=euro.id, amount_currency=-100.0),
                        line(payable, 0.0, currency_id=euro.id, amount_currency=100.0),
                    ]))

    def test_a_payment_of_a_miscellaneous_journal_is_held(self):
        # By a payment method that names no journal, which whoever registers payments may make. No cash box stands behind it.
        accountant = self.who("accountant")
        method = self.env["account.payment.method.line"].with_user(accountant).create({
            "name": "Transfer", "payment_method_id": self.env.ref("account.account_payment_method_manual_out").id,
            "journal_id": False})
        payment = self.env["account.payment"].with_user(accountant).create({
            "payment_type": "outbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
            "journal_id": self.company_data["default_journal_misc"].id, "payment_method_line_id": method.id,
            "partner_bank_id": self.untrusted.id})
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()

    def test_money_out_of_a_branchs_bank_is_held(self):
        # The outstanding account of the branch's bank is the parent's, so a cash payment of the parent may be booked on it.
        branch = self.env["res.company"].create({"name": "Branch", "parent_id": self.company.id})
        self.env.user.company_ids += branch
        outstanding = self.env["account.account"].create({"name": "Outstanding, branch bank", "code": "999911",
                                                          "account_type": "asset_current", "reconcile": True})
        bank = self.env["account.journal"].with_company(branch).create({
            "name": "Branch bank", "type": "bank", "code": "BNKB", "company_id": branch.id})
        bank.outbound_payment_method_line_ids[:1].payment_account_id = outstanding
        payment = self.payment("accountant", self.untrusted, journal=self.cash_journal)
        payment.write({"outstanding_account_id": outstanding.id})
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()

    def test_every_refused_payment_of_a_batch_is_named(self):
        payments = self.payment("accountant", self.untrusted) | self.payment("accountant", None, partner=self.other_supplier) \
            | self.payment("accountant", self.trusted)
        with self.assertRaises(ValidationError) as caught:
            payments.write({"state": "paid"})
        lines = str(caught.exception).splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn(NOT_TRUSTED, lines[0])
        self.assertIn(NO_ACCOUNT, lines[1])

    def test_register_payment_names_every_refused_payment_of_a_batch(self):
        # Pay on several bills of the list: the wizard makes all payments in one create, and Odoo writes the entry and the
        # state of each by itself (account/models/account_payment.py, `_generate_journal_entry`).
        nobody = self.env["res.partner"].create({"name": "No Account Ltd"})
        bills = self.bill(self.trusted) | self.bill(self.untrusted)
        for partner, account in ((self.dealer, self.dealer_untrusted), (nobody, self.dealer_untrusted.browse())):
            bill = self._create_invoice(move_type="in_invoice", partner_id=partner.id, partner_bank_id=account.id,
                                        invoice_line_ids=[self._prepare_invoice_line(price_unit=100.0)])
            bill.action_post()
            bills |= bill
        with self.assertRaises(ValidationError) as caught:
            self.register("accountant", bills)
        lines = str(caught.exception).splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(all(line.startswith("Payment of ") for line in lines), "no number that goes with the refusal")
        for text, name in ((NOT_TRUSTED, self.supplier.name), (NOT_TRUSTED, self.dealer.name), (NO_ACCOUNT, nobody.name)):
            self.assertTrue(any(text in line and name in line for line in lines), (name, lines))
        self.assertFalse(self.env["account.payment"].search([("partner_id", "in", bills.partner_id.ids)]))

    def test_money_out_of_any_bank_account_is_held(self):
        accountant = self.who("accountant")
        Payment = self.env["account.payment"].with_user(accountant)
        values = {"partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
                  "partner_bank_id": self.untrusted.id}
        # A cash journal's payment whose own lines credit the bank journal's account.
        with self.refused(ValidationError, NOT_TRUSTED):
            Payment.create(dict(values, payment_type="outbound", journal_id=self.cash_journal.id,
                                line_ids=self.own_lines(100.0, -1)))
        # An incoming payment of one bank journal that credits another bank journal's account, with a line of nothing on
        # its own, so that its own liquidity line shows no money out.
        second = self.env["account.journal"].create({"name": "Second bank", "type": "bank", "code": "BNK8"})
        payable = self.company_data["default_account_payable"]
        lines = [
            Command.create({"name": "other bank", "account_id": second.default_account_id.id, "balance": -100.0,
                            "partner_id": self.supplier.id}),
            Command.create({"name": "own bank", "account_id": self.bank_journal.default_account_id.id, "balance": 0.0,
                            "partner_id": self.supplier.id}),
            Command.create({"name": "payable", "account_id": payable.id, "balance": 100.0,
                            "partner_id": self.supplier.id}),
        ]
        with self.refused(ValidationError, NOT_TRUSTED):
            Payment.create(dict(values, payment_type="inbound", journal_id=self.bank_journal.id, line_ids=lines))
        # A cash journal's payment whose own lines credit the outstanding account of a bank journal's payment method.
        outstanding = self.env["account.account"].create({"name": "Outstanding payments, second bank", "code": "999901",
                                                          "account_type": "asset_current", "reconcile": True})
        second.outbound_payment_method_line_ids[:1].payment_account_id = outstanding
        with self.refused(ValidationError, NOT_TRUSTED):
            Payment.create(dict(values, payment_type="outbound", journal_id=self.cash_journal.id, line_ids=[
                Command.create({"name": "outstanding", "account_id": outstanding.id, "balance": -100.0,
                                "partner_id": self.supplier.id}),
                Command.create({"name": "payable", "account_id": payable.id, "balance": 100.0,
                                "partner_id": self.supplier.id}),
            ]))
        self.assertFalse(self.env["account.payment"].search([("partner_bank_id", "=", self.untrusted.id)]))

    def test_a_bank_payment_that_credits_its_own_bank_is_money_out_whatever_it_debits(self):
        # An incoming payment whose own lines credit its bank journal's account and debit another bank journal's account:
        # all told the company's banks hold the same, but the money leaves this bank.
        second = self.env["account.journal"].create({"name": "Second bank", "type": "bank", "code": "BNK8"})
        payable = self.company_data["default_account_payable"]
        lines = [
            Command.create({"name": "own bank", "account_id": self.bank_journal.default_account_id.id, "balance": -100.0,
                            "partner_id": self.supplier.id}),
            Command.create({"name": "other bank", "account_id": second.default_account_id.id, "balance": 100.0,
                            "partner_id": self.supplier.id}),
            Command.create({"name": "payable", "account_id": payable.id, "balance": 0.0, "partner_id": self.supplier.id}),
        ]
        with self.refused(ValidationError, NOT_TRUSTED):
            self.env["account.payment"].with_user(self.who("accountant")).create({
                "payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
                "journal_id": self.bank_journal.id, "partner_bank_id": self.untrusted.id, "line_ids": lines,
            })
        self.assertFalse(self.env["account.payment"].search([("partner_bank_id", "=", self.untrusted.id)]))

    def test_a_cash_payment_given_the_banks_account_as_its_outstanding_one_is_held(self):
        # `outstanding_account_id` is computed, but the ORM takes it in a write, and Odoo counts it among the payment's own
        # accounts (account/models/account_payment.py, `_get_valid_liquidity_accounts`): the entry then credits the bank.
        payment = self.payment("accountant", self.untrusted, journal=self.cash_journal)
        payment.write({"outstanding_account_id": self.bank_journal.default_account_id.id})
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()

    def test_a_cash_payment_turned_to_the_banks_account_after_it_was_posted_is_held(self):
        accountant = self.who("accountant")
        payment = self.payment("accountant", self.untrusted, journal=self.cash_journal)
        payment.action_post()
        entry = payment.move_id.with_user(accountant)
        credited = entry.line_ids.filtered("credit")
        with self.refused(ValidationError, NOT_TRUSTED):
            entry.button_draft()
            entry.write({"line_ids": [Command.update(credited.id, {"account_id": self.bank_journal.default_account_id.id})]})
            entry.action_post()
            payment.write({"state": "in_process"})

    def test_a_cash_payment_by_a_payment_method_taken_off_the_bank_is_held(self):
        # Odoo keeps a used payment method that is removed from its journal, without a journal and with its account, and
        # any payment may name it (account/models/account_payment.py, `_check_payment_method_line_id`).
        method = self.outbound_payment_method_line
        method.payment_account_id = self.bank_journal.default_account_id
        method.journal_id = False
        payment = self.payment("accountant", self.untrusted, journal=self.cash_journal)
        payment.write({"payment_method_line_id": method.id})
        self.assertEqual(payment.outstanding_account_id, self.bank_journal.default_account_id)
        with self.refused(ValidationError, NOT_TRUSTED):
            payment.action_post()

    def test_a_payment_method_does_not_lend_the_banks_account_to_a_cash_journal(self):
        # The payment check reads the accounts of the payment methods, so they are for administrators only.
        accountant = self.who("accountant")
        bank_account = self.bank_journal.default_account_id
        method = self.cash_journal.outbound_payment_method_line_ids[:1]
        with self.refused(AccessError, METHODS):
            method.with_user(accountant).write({"payment_account_id": bank_account.id})
        with self.refused(AccessError, METHODS):
            self.outbound_payment_method_line.with_user(accountant).write({"journal_id": self.cash_journal.id})
        with self.refused(AccessError, METHODS):
            self.outbound_payment_method_line.with_user(accountant).unlink()
        for context, vals in (({}, {"payment_account_id": bank_account.id}),
                              ({"default_payment_account_id": bank_account.id}, {})):
            with self.refused(AccessError, METHODS):
                self.env["account.payment.method.line"].with_user(accountant).with_context(**context).create({
                    "name": "By hand", "payment_method_id": method.payment_method_id.id,
                    "journal_id": self.cash_journal.id, **vals})
        method.with_user(accountant).write({"name": "Petty cash"})
        method.with_user(self.who("owner")).write(
            {"payment_account_id": self.outbound_payment_method_line.payment_account_id.id})

    def test_a_payment_methods_account_sent_with_a_fraction_is_a_change(self):
        # 26.0 equals 26 in Python, and Odoo stores no link for it (orm/fields_relational.py, `convert_to_cache`).
        method = self.outbound_payment_method_line
        for name in ("payment_account_id", "journal_id"):
            before = method[name]
            self.assertTrue(before, "the scene")
            with self.subTest(field=name), self.refused(AccessError, METHODS):
                method.with_user(self.who("accountant")).write({name: float(before.id)})
            self.assertEqual(method[name], before)

    def test_the_outstanding_accounts_all_journals_share_are_the_banks_for_a_bank_payment(self):
        # As a new Community database has it: no payment method names an account, and every journal books its payments on the
        # company's Outstanding Receipts and Outstanding Payments (account/models/account_payment.py,
        # `_get_outstanding_account`).
        outstanding = self.outbound_payment_method_line.payment_account_id
        (self.inbound_payment_method_line | self.outbound_payment_method_line).payment_account_id = False
        payable = self.company_data["default_account_payable"]

        def lines(*credited):
            return [Command.create({"name": "out", "account_id": account.id, "balance": -50.0,
                                    "partner_id": self.supplier.id}) for account in credited] + [
                Command.create({"name": "payable", "account_id": payable.id, "balance": 50.0 * len(credited),
                                "partner_id": self.supplier.id})]

        values = {"payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id,
                  "amount": 100.0, "journal_id": self.bank_journal.id, "partner_bank_id": self.untrusted.id}
        # Two credited lines, which `_seek_for_lines` calls write-off lines: one on each account, or both on one.
        other = self.env["account.account"].create({"name": "In between", "code": "999902", "account_type": "asset_current"})
        for credited in ((outstanding, outstanding), (other, other)):
            with self.subTest(credited=credited[0].name), self.refused(ValidationError, NOT_TRUSTED):
                self.env["account.payment"].with_user(self.who("accountant")).create(
                    dict(values, line_ids=lines(*credited)))
        # Ordinary payments go as before: cash, which books on the same account, money in, and out to a trusted account.
        cash = self.payment("accountant", None, journal=self.cash_journal)
        incoming = self.payment("accountant", None, partner=self.dealer, payment_type="inbound", partner_type="customer")
        sent = self.payment("accountant", self.trusted)
        (cash | incoming | sent).action_post()
        self.assertEqual(cash.move_id.line_ids.filtered("credit").account_id, outstanding)
        self.assertTrue(all(payment.state in SENT for payment in cash | incoming | sent))
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", self.untrusted).action_post()

    def test_a_merge_that_moves_a_sent_payment_onto_an_untrusted_account_is_refused(self):
        # A source account with the number of one of the destination's is folded into it by SQL, its payments with it
        # (base/wizard/base_partner_merge.py, `_merge_bank_accounts`), here onto an untrusted account with another clearing
        # number.
        owner = self.who("owner")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        twin = self.env["res.partner"].with_user(owner).create({"name": "Harrow Rotors (2)"})
        twin_account = self.enter("owner", "GB00 HARR 0001", partner=twin, clearing_number="99-99-99")

        def merge():
            self.env["base.partner.merge.automatic.wizard"].with_user(owner).create({
                "partner_ids": [Command.set((self.supplier | twin).ids)], "dst_partner_id": twin.id,
            }).action_merge()

        with self.refused(ValidationError, NOT_TRUSTED):
            merge()
        self.env.invalidate_all()
        self.assertEqual((payment.partner_bank_id, payment.partner_id), (self.trusted, self.supplier),
                         "the whole merge is rolled back")
        # Once another person trusts the destination's account, the same merge goes through.
        twin_account.with_user(self.who("owner_two")).write({"allow_out_payment": True})
        merge()
        self.env.invalidate_all()
        self.assertEqual((payment.partner_bank_id, payment.partner_id), (twin_account, twin))
        self.assertEqual(payment.vinsetra_sent_to, "%d,%d" % (twin_account.id, twin.id), "judged, and recorded")

    def test_a_merge_untrusts_the_archived_accounts_it_moves(self):
        # An archived account loses its trust too when a merge moves it.
        owner = self.who("owner")
        self.other_trusted.with_user(self.who("purchasing")).write({"active": False})
        self.merge("owner", self.supplier | self.other_supplier, self.supplier)
        moved = self.other_trusted.with_context(active_test=False)
        self.assertEqual(moved.partner_id, self.supplier)
        self.assertFalse(moved.allow_out_payment)
        self.assertEqual((moved.vinsetra_entered_by_id, moved.vinsetra_editor_ids), (owner, owner))
        moved.with_user(self.who("purchasing")).write({"active": True})
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", moved).action_post()

    def test_a_merge_leaves_the_payments_it_moves_as_they_were_sent(self):
        # The merge un-trusts the active account it moves (above) and moves by SQL the payee of a payment sent to it. The
        # payment keeps its account, and the Accountant still marks it paid.
        payment = self.payment("accountant", self.other_trusted, partner=self.other_supplier)
        payment.action_post()
        self.merge("owner", self.supplier | self.other_supplier, self.supplier)
        self.assertEqual((payment.partner_id, payment.partner_bank_id), (self.supplier, self.other_trusted))
        self.assertFalse(self.other_trusted.allow_out_payment)
        payment.with_user(self.who("accountant")).action_validate()
        self.assertEqual(payment.state, "paid")

    def test_a_contact_under_the_company_is_not_the_company(self):
        # Anyone who may write contacts may put one under the company and move it out again (`parent_id`).
        owner, purchasing = self.who("owner"), self.who("purchasing")
        shell = self.env["res.partner"].with_user(owner).create({"name": "Shell", "parent_id": self.company.partner_id.id})
        account = self.enter("owner", "GB00 SHEL 0001", partner=shell)
        with self.refused(UserError, TWO_PEOPLE):
            account.with_user(owner).write({"allow_out_payment": True})
        petty = self.env["res.partner"].with_user(purchasing).create({"name": "Petty", "parent_id": self.company.partner_id.id})
        with self.refused(ValidationError, NO_ACCOUNT):
            self.payment("purchasing", None, partner=petty).action_post()

    def test_a_payment_to_a_company_of_this_database_needs_no_account(self):
        # One company of the database pays the other's bill, and no company has a bank account typed in.
        sister = self.env["res.company"].create({"name": "Sister Company"})
        bill = self._create_invoice(move_type="in_invoice", partner_id=sister.partner_id.id,
                                    invoice_line_ids=[self._prepare_invoice_line(price_unit=100.0)])
        bill.action_post()
        payments = self.register("accountant", bill)
        self.assertTrue(payments and all(p.state in SENT for p in payments))
        self.assertFalse(payments.partner_bank_id)
        # Not the company the money leaves: such a payment names nobody it goes to, and could be matched with a supplier's bill.
        with self.refused(ValidationError, NO_ACCOUNT):
            self.payment("accountant", None, partner=self.company.partner_id).action_post()
        # An account typed in for it is still held to the rule.
        account = self.enter("owner", "GB00 SIST 0001", partner=sister.partner_id)
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", account, partner=sister.partner_id).action_post()

    def test_a_branchs_payment_from_the_parents_bank_to_the_parent_needs_an_account(self):
        # A payment of a journal of the parent company may belong to its branch (account/models/account_payment.py,
        # `_compute_company_id`), and names nobody the money goes to all the same.
        branch = self.env["res.company"].create({"name": "Branch", "parent_id": self.company.id})
        self.env.cr.precommit.run()  # Odoo gives a new branch its accounts at the end of the transaction
        self.who("accountant").company_ids |= branch
        payment = self.payment("accountant", None, partner=self.company.partner_id).with_context(
            allowed_company_ids=[self.company.id, branch.id])
        payment.write({"company_id": branch.id})
        payment.write({"partner_bank_id": False})
        self.assertEqual((payment.company_id, payment.journal_id), (branch, self.bank_journal), "the scene")
        with self.refused(ValidationError, NO_ACCOUNT):
            payment.action_post()

    def test_a_company_of_this_database_is_not_merged_with_a_supplier(self):
        # Merged, the supplier would be the company: its payments would need no account and one person would trust its
        # accounts. "Contact / Creation" may give the company's contact the e-mail Odoo compares.
        sister = self.env["res.company"].create({"name": "Old Sister"})
        sister.active = False
        self.assertEqual(sister.partner_id.email, self.supplier.email)
        for partners, dst in ((self.supplier | sister.partner_id, self.supplier),
                              (self.supplier | sister.partner_id, sister.partner_id)):
            with self.refused(UserError, OWN_COMPANY):
                self.merge("contacts", partners, dst)
        self.env.invalidate_all()
        self.assertNotEqual(sister.partner_id, self.supplier)
        self.merge("admin", self.supplier | sister.partner_id, sister.partner_id)
        self.assertFalse(self.supplier.exists(), "an administrator still merges them")

    def test_a_contact_moved_under_the_payee_does_not_lend_its_account(self):
        # Anyone who may write contacts may put one under another company (`parent_id`); the payee's commercial partner
        # is then the same for both, but the account is still the other contact's.
        self.other_supplier.with_user(self.who("purchasing")).write({"parent_id": self.supplier.id})
        self.assertEqual(self.other_trusted.partner_id.commercial_partner_id, self.supplier)
        with self.refused(ValidationError, NOT_THE_PAYEES):
            self.payment("accountant", self.other_trusted).action_post()

    def test_a_journal_with_entries_neither_becomes_nor_stops_being_a_bank_journal(self):
        owner = self.who("owner")
        self.payment("accountant", self.trusted).action_post()
        with self.refused(UserError, STAYS_BANK):
            self.bank_journal.with_user(owner).write({"type": "cash"})
        self.assertEqual(self.bank_journal.type, "bank")
        # A bank journal with nothing in it may still become another type, as in Odoo; once it holds a payment made as
        # cash, it cannot turn back into bank with that payment, which the guard never saw.
        spare = self.env["account.journal"].with_user(owner).create({"name": "Spare", "type": "bank", "code": "BNK7"})
        spare.with_user(owner).write({"type": "cash"})
        self.assertEqual(spare.type, "cash")
        self.payment("accountant", self.untrusted, journal=spare).action_post()
        with self.refused(UserError, STAYS_BANK):
            spare.with_user(owner).write({"type": "bank"})
        self.assertEqual(spare.type, "cash")
        # Superuser code too, as the payment guard holds it: a bank journal turned into cash for a payment to an untrusted
        # account and back.
        with self.refused(UserError, STAYS_BANK):
            self.bank_journal.sudo().write({"type": "cash"})
        self.assertEqual(self.bank_journal.type, "bank")
        # A payment sent without an entry (it names no outstanding account) counts too.
        till = self.env["account.journal"].with_user(owner).create({"name": "New till", "type": "cash", "code": "CSH9"})
        payment = self.payment("owner", self.untrusted, journal=till)
        payment.write({"outstanding_account_id": False})
        payment.write({"state": "in_process"})
        self.assertFalse(payment.move_id)
        with self.refused(UserError, STAYS_BANK):
            till.with_user(owner).write({"type": "bank"})

    # ---- two people

    def test_purchasing_enters_the_owner_trusts_the_accountant_pays(self):
        account = self.enter("purchasing", "GB00 HARR 0003")
        self.assertEqual(account.vinsetra_entered_by_id, self.who("purchasing"))
        self.assertFalse(account.allow_out_payment)
        with self.refused(UserError, "You do not have the rights to trust"):
            account.with_user(self.who("purchasing")).write({"allow_out_payment": True})
        with Form(account.with_user(self.who("owner"))) as form:
            form.allow_out_payment = True
        self.assertTrue(account.allow_out_payment)
        payment = self.payment("accountant", account)
        payment.action_post()
        self.assertIn(payment.state, SENT)

    def test_the_owner_cannot_trust_an_account_they_entered(self):
        # Through the API: the account is made, untrusted, as for a user without the right (account/models/res_partner_bank.py,
        # `create`).
        account = self.enter("owner", "GB00 HARR 0004", allow_out_payment=True)
        self.assertFalse(account.allow_out_payment)
        self.assertEqual(account.vinsetra_entered_by_id, self.who("owner"))
        with self.refused(UserError, TWO_PEOPLE):
            account.with_user(self.who("owner")).write({"allow_out_payment": True})
        self.assertFalse(account.with_user(self.who("owner")).user_has_group_validate_bank_account)
        # Through the form: the toggle is read-only on a new account and on one the Owner entered.
        form = Form(self.env["res.partner.bank"].with_user(self.who("owner")))
        with self.assertRaises(AssertionError):
            form.allow_out_payment = True
        with self.assertRaises(AssertionError):
            Form(account.with_user(self.who("owner"))).allow_out_payment = True
        # A second person trusts it.
        account.with_user(self.who("owner_two")).write({"allow_out_payment": True})
        self.assertTrue(account.allow_out_payment)

    def test_changing_where_the_money_goes_makes_the_changer_the_author(self):
        account = self.enter("purchasing", "GB00 HARR 0005")
        owner = self.who("owner")
        with self.refused(UserError, TWO_PEOPLE):
            account.with_user(owner).write({"acc_number": "GB00 HARR 0006", "allow_out_payment": True})
        self.assertEqual(account.vinsetra_entered_by_id, self.who("purchasing"))
        form = Form(account.with_user(owner))
        form.acc_number = "GB00 HARR 0007"
        with self.assertRaises(AssertionError):
            form.allow_out_payment = True
        form.save()
        self.assertEqual(account.vinsetra_entered_by_id, owner)
        with self.refused(UserError, TWO_PEOPLE):
            account.with_user(owner).write({"allow_out_payment": True})
        # A field that does not say where the money goes keeps the author.
        other = self.enter("purchasing", "GB00 HARR 0008")
        other.with_user(owner).write({"currency_id": self.company.currency_id.id})
        self.assertEqual(other.vinsetra_entered_by_id, self.who("purchasing"))
        for number, name, value in (("GB00 HARR 0018", "acc_holder_name", "Harrow Rotors Ltd"),
                                    ("GB00 HARR 0019", "clearing_number", "12-34-56")):
            changed = self.enter("purchasing", number)
            changed.with_user(owner).write({name: value})
            self.assertEqual(changed.vinsetra_entered_by_id, owner, name)

    def test_the_toggle_locks_on_any_change_of_where_the_money_goes_in_the_form(self):
        # Odoo recomputes the right to trust, in the form, on a new number only (account/models/res_partner_bank.py,
        # `_compute_user_has_group_validate_bank_account`, `@api.depends('acc_number')`); the module adds the rest.
        owner = self.who("owner")
        for number, name, value in (("GB00 HARR 0020", "acc_holder_name", "Harrow Rotors Ltd"),
                                    ("GB00 HARR 0021", "clearing_number", "12-34-56")):
            waiting = self.enter("purchasing", number)
            Form(waiting.with_user(owner)).allow_out_payment = True  # the Owner may trust what Purchasing entered
            form = Form(waiting.with_user(owner))
            setattr(form, name, value)
            with self.assertRaises(AssertionError, msg=name):
                form.allow_out_payment = True

    def test_nobody_who_changed_it_since_it_was_trusted_can_trust_it(self):
        owner, purchasing, owner_two = self.who("owner"), self.who("purchasing"), self.who("owner_two")
        account = self.enter("owner", "GB00 HARR 0100")
        # Somebody else's later change does not free the Owner: both changed where the money goes.
        account.with_user(purchasing).write({"acc_holder_name": "Harrow Rotors Ltd"})
        self.assertEqual(account.vinsetra_entered_by_id, purchasing)
        self.assertEqual(account.vinsetra_editor_ids, owner | purchasing)
        with self.refused(UserError, TWO_PEOPLE):
            account.with_user(owner).write({"allow_out_payment": True})
        self.assertFalse(account.with_user(owner).user_has_group_validate_bank_account)
        # The third person trusts it, and the list starts again.
        account.with_user(owner_two).write({"allow_out_payment": True})
        self.assertTrue(account.allow_out_payment)
        self.assertFalse(account.vinsetra_editor_ids)
        # Our context key, sent by a caller, is not the module's own: it lets nobody trust.
        fresh = self.enter("owner", "GB00 HARR 0101")
        self.assertFalse(fresh.with_user(owner).with_context(**{UNTRUST_KEY: True})._user_can_trust())

    def test_superuser_code_that_moves_a_trusted_account_untrusts_it(self):
        # The merge of two contacts, for one: an account it moves loses its trust.
        owner = self.who("owner")
        wizard = self.env["base.partner.merge.automatic.wizard"].with_user(owner).create({
            "partner_ids": [Command.set((self.supplier | self.other_supplier).ids)],
            "dst_partner_id": self.supplier.id,
        })
        wizard.action_merge()
        moved = self.other_trusted.exists()
        self.assertEqual(moved.partner_id, self.supplier)
        self.assertFalse(moved.allow_out_payment)
        self.assertEqual(moved.vinsetra_editor_ids, owner)
        with self.refused(ValidationError, NOT_TRUSTED):
            self.payment("accountant", moved).action_post()
        with self.refused(UserError, TWO_PEOPLE):
            moved.with_user(owner).write({"allow_out_payment": True})
        moved.with_user(self.who("owner_two")).write({"allow_out_payment": True})
        self.assertTrue(moved.allow_out_payment)
        # Superuser code that names the account's people itself still changes where the money goes.
        moved.sudo().write({"acc_number": "GB00 LUMS 0140", "vinsetra_entered_by_id": owner.id})
        self.assertFalse(moved.allow_out_payment)
        self.assertEqual(moved.vinsetra_entered_by_id, owner)

    def test_accounts_made_before_the_module_get_their_people_from_odoo(self):
        owner = self.who("owner")
        untrusted = self.enter("owner", "GB00 HARR 0102")
        trusted = self.enter("purchasing", "GB00 HARR 0103")
        trusted.with_user(owner).write({"allow_out_payment": True})
        (untrusted | trusted).sudo().write({"vinsetra_entered_by_id": False, "vinsetra_editor_ids": [Command.clear()]})
        post_init_hook(self.env)
        self.assertEqual(untrusted.vinsetra_entered_by_id, owner)
        self.assertIn(owner, untrusted.vinsetra_editor_ids)
        with self.refused(UserError, TWO_PEOPLE):
            untrusted.with_user(owner).write({"allow_out_payment": True})
        self.assertEqual(trusted.vinsetra_entered_by_id, self.who("purchasing"))
        self.assertFalse(trusted.vinsetra_editor_ids)

    def test_the_installation_leaves_no_trace_on_contacts_and_payments(self):
        account = self.enter("owner", "GB00 HARR 0104")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.env.flush_all()
        self.env.cr.execute("DELETE FROM vinsetra_bank_guard_editor_rel WHERE bank_id = %s", [account.id])
        for table, column, record in (("res_partner_bank", "vinsetra_entered_by_id", account),
                                      ("account_payment", "vinsetra_sent_to", payment)):
            self.env.cr.execute(f"UPDATE {table} SET {column} = NULL, write_date = '2026-01-05', write_uid = %s WHERE id = %s",
                                [self.who("owner").id, record.id])
        self.env.invalidate_all()
        notes = len(self.supplier.message_ids)
        post_init_hook(self.env)
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual((account.vinsetra_entered_by_id, account.vinsetra_editor_ids), (self.who("owner"),) * 2)
        self.assertEqual(payment.vinsetra_sent_to, "%d,%d" % (self.trusted.id, self.supplier.id))
        self.assertEqual(len(self.supplier.message_ids), notes, "no note on the contact")
        for record in (account, payment):
            self.assertEqual((record.write_uid, str(record.write_date)), (self.who("owner"), "2026-01-05 00:00:00"))

    def test_payments_sent_before_the_module_are_still_marked_paid(self):
        # As the module finds them at its installation: no recipient recorded, on one an account that is not trusted, on the
        # other no account at all.
        owner, accountant = self.who("owner"), self.who("accountant")
        to_untrusted = self.payment("accountant", self.trusted)
        to_nowhere = self.payment("accountant", self.other_trusted, partner=self.other_supplier)
        payments = to_untrusted | to_nowhere
        payments.action_post()
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        self.env.flush_all()
        self.env.cr.execute("UPDATE account_payment SET vinsetra_sent_to = NULL WHERE id = ANY(%s)", [payments.ids])
        self.env.cr.execute("UPDATE account_payment SET partner_bank_id = NULL WHERE id = %s", [to_nowhere.id])
        self.env.invalidate_all()
        for payment, text in ((to_untrusted, NOT_TRUSTED), (to_nowhere, NO_ACCOUNT)):
            with self.refused(ValidationError, text):
                payment.with_user(accountant).action_validate()
        post_init_hook(self.env)
        payments.with_user(accountant).action_validate()
        self.assertEqual(payments.mapped("state"), ["paid", "paid"])

    def test_the_author_may_untrust(self):
        account = self.enter("owner", "GB00 HARR 0009")
        account.with_user(self.who("owner_two")).write({"allow_out_payment": True})
        self.assertTrue(account.with_user(self.who("owner")).user_has_group_validate_bank_account)
        account.with_user(self.who("owner")).write({"allow_out_payment": False})
        self.assertFalse(account.allow_out_payment)
        # Un-trusting an untrusted account it entered is no error either (an import, a list edit).
        account.with_user(self.who("owner")).write({"allow_out_payment": False})

    def test_the_author_is_recorded_and_cannot_be_set_by_hand(self):
        owner, purchasing = self.who("owner"), self.who("purchasing")
        account = self.enter("purchasing", "GB00 HARR 0010")
        with self.refused(UserError, BY_HAND):
            account.with_user(owner).write({"vinsetra_entered_by_id": purchasing.id})
        with self.refused(UserError, BY_HAND):
            self.enter("owner", "GB00 HARR 0011", vinsetra_entered_by_id=purchasing.id)
        with self.refused(UserError, BY_HAND):
            account.with_user(owner).write({"vinsetra_editor_ids": [Command.clear()]})
        with self.refused(UserError, BY_HAND):
            self.enter("owner", "GB00 HARR 0021", vinsetra_editor_ids=[Command.set(purchasing.ids)])
        made = self.env["res.partner.bank"].with_user(owner).with_context(
            default_vinsetra_entered_by_id=purchasing.id).create({"acc_number": "GB00 HARR 0012",
                                                                  "partner_id": self.supplier.id})
        self.assertEqual(made.vinsetra_entered_by_id, owner, "a default_ key does not name somebody else")
        account.sudo().write({"vinsetra_entered_by_id": owner.id})
        self.assertEqual(account.vinsetra_entered_by_id, owner, "superuser code may")

    def test_the_change_of_author_shows_in_the_history(self):
        account = self.enter("owner", "GB00 HARR 0013")
        account.with_user(self.who("purchasing")).write({"acc_number": "GB00 HARR 0014"})
        trackings = self.env["mail.tracking.value"].sudo().search([
            ("field_id.model", "=", "res.partner.bank"), ("field_id.name", "=", "vinsetra_entered_by_id"),
            ("new_value_integer", "=", self.who("purchasing").id),
        ])
        self.assertTrue(trackings, "the history names who changed the account")
        self.assertTrue(any(t.mail_message_id.author_id == self.who("purchasing").partner_id for t in trackings))

    def test_a_trusted_accounts_holder_bank_and_clearing_number_are_locked(self):
        owner = self.who("owner")
        bank = self.env["res.bank"].create({"name": "Fenwick Bank", "bic": "FENWGB22"})
        for vals in ({"acc_holder_name": "Somebody Else"}, {"bank_id": bank.id}, {"clearing_number": "99-99-99"}):
            with self.refused(UserError, LOCKED):
                self.trusted.with_user(owner).write(vals)
        # Odoo's own lock, unchanged: the number.
        with self.refused(UserError, "You cannot modify the account number"):
            self.trusted.with_user(owner).write({"acc_number": "GB00 EVIL 0001"})
        # Un-trusted in the same write, it may change, and its changer becomes its author.
        account = self.enter("purchasing", "GB00 HARR 0015")
        account.with_user(self.who("owner_two")).write({"allow_out_payment": True})
        account.with_user(owner).write({"acc_holder_name": "Harrow Rotors Ltd", "allow_out_payment": False})
        self.assertFalse(account.allow_out_payment)
        self.assertEqual(account.vinsetra_entered_by_id, owner)
        self.assertEqual(account.vinsetra_editor_ids, owner)

    def test_refused_drafts_are_told_apart(self):
        untrusted = self.enter("purchasing", "GB00 HARR 0170")
        first, second = (self.payment("accountant", untrusted, amount=amount, memo=memo)
                         for amount, memo in ((120.0, "HRW-1"), (340.0, False)))
        with self.assertRaises(ValidationError) as caught:
            (first | second).action_post()
        lines = str(caught.exception).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertNotIn("Draft Payment", str(caught.exception))
        self.assertIn("120.00", lines[0])
        self.assertIn("(HRW-1)", lines[0])
        self.assertIn("340.00", lines[1])
        self.assertNotIn("(", lines[1].split(":")[0])
        # A payment of an earlier transaction is called by its number: a refusal does not take that one back.
        untrusted.with_user(self.who("owner")).write({"allow_out_payment": True})
        first.action_post()
        first.action_draft()
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE account_payment SET create_date = create_date - interval '1 day' WHERE id = %s", [first.id])
        first.invalidate_recordset(["create_date"])
        untrusted.with_user(self.who("owner")).write({"allow_out_payment": False})
        with self.refused(ValidationError, "Payment %s: the bank account" % first.name):
            first.action_post()

    def test_the_codes_a_bank_reads_in_place_of_the_number_are_locked_too(self):
        # Odoo's country modules add them, and the QR code of a payment shows them in place of the account number. This
        # database may have none of them, so a field every database has stands in for one here.
        Bank = self.env["res.partner.bank"]
        routing = Bank._vinsetra_routing_fields()
        for name in ("proxy_type", "proxy_value", "l10n_ch_qr_iban", "l10n_mx_edi_clabe", "aba_bsb", "l10n_kh_merchant_id"):
            self.assertEqual(name in routing, name in Bank._fields)
        purchasing = self.who("purchasing")
        with patch.object(type(Bank), "_vinsetra_routing_fields", lambda self: (*routing, "note")):
            with self.refused(UserError, LOCKED):
                self.trusted.with_user(purchasing).write({"note": "pay to PROXY-0001"})
            payment = self.payment("accountant", self.trusted)
            payment.action_post()
            with self.refused(UserError, KEEPS):
                self.trusted.with_user(self.who("owner")).write({"allow_out_payment": False, "note": "pay to PROXY-0001"})
            account = self.enter("owner", "GB00 HARR 0150")
            account.with_user(purchasing).write({"note": "pay to PROXY-0001"})
            self.assertEqual(account.vinsetra_editor_ids, self.who("owner") | purchasing)

    def test_buyers_have_a_screen_for_the_accounts_they_enter(self):
        # Odoo shows bank accounts on a contact's page "Invoicing", which only the users of Invoicing see.
        menu = self.env.ref("vinsetra_account_bank_guard.menu_vendor_bank_accounts")
        for role, number in (("records", "GB00 HARR 0160"), ("purchase_admin", "GB00 HARR 0161")):
            with self.subTest(role=role):
                user = self.who(role)
                self.assertFalse(user.has_group("account.group_account_invoice"))
                self.assertIn(menu.id, self.env["ir.ui.menu"].with_user(user)._visible_menu_ids())
                Bank = self.env[menu.action.res_model].with_user(user)
                views = Bank.get_views(menu.action.with_user(user).sudo().views, {"toolbar": True})["views"]
                # In the group of the form itself, with the Employees app too, which has a block of its own there.
                form = etree.fromstring(views["form"]["arch"])
                for name in ("vinsetra_entered_by_id", "vinsetra_editor_ids"):
                    self.assertEqual([node.getparent().tag for node in form.iterfind(f".//field[@name='{name}']")], ["group"])
                form = Form(Bank)
                form.acc_number = number
                form.partner_id = self.supplier
                account = form.save()
                self.assertEqual((account.partner_id, account.allow_out_payment), (self.supplier, False))
                self.assertIn(account, Bank.search([("partner_id", "=", self.supplier.id)]))
        self.assertNotIn(menu.id, self.env["ir.ui.menu"].with_user(self.who("buyer"))._visible_menu_ids())

    def test_the_person_who_checks_accounts_has_a_list_of_them(self):
        # The narrowest person who can trust: the right alone lets nobody write an account (base/security/
        # ir.model.access.csv, res_partner_bank lines).
        right = "base.group_user,account.group_account_invoice,account.group_validate_bank_account"
        menu = self.env.ref("vinsetra_account_bank_guard.menu_bank_accounts_to_check")
        for login, groups, may in (
                ("guard_right_only", right, False), ("guard_right_contacts", right + ",base.group_partner_manager", True),
                ("guard_right_records", right + ",vinsetra_account_bank_guard.group_supplier_records", True)):
            with self.subTest(login=login):
                checker = new_test_user(self.env, login=login, groups=groups, company_id=self.company.id,
                                        company_ids=[Command.set(self.company.ids)])
                self.assertIn(menu.id, self.env["ir.ui.menu"].with_user(checker)._visible_menu_ids())
                account = self.enter("purchasing", "GB00 HARR %s" % login)
                Bank = self.env[menu.action.res_model].with_user(checker)
                self.assertIn(account, Bank.search([("allow_out_payment", "=", False)]))
                view = Bank.get_views([(menu.action.sudo().view_id.id, "list")])["views"]["list"]["arch"]
                self.assertRegex(view, r'name="partner_id"[^>]*optional="show"')
                if may:
                    account.with_user(checker).write({"allow_out_payment": True})
                else:
                    with self.assertRaises(AccessError):
                        account.with_user(checker).write({"allow_out_payment": True})
                self.assertEqual(account.allow_out_payment, may)
        self.assertNotIn(menu.id, self.env["ir.ui.menu"].with_user(self.who("accountant"))._visible_menu_ids())

    def test_purchasing_touches_the_accounts_of_outside_contacts_only(self):
        purchasing = self.who("purchasing")
        # A colleague, a company of this database, and a customer company one of whose people has a user.
        gulf = self.env["res.partner"].create({"name": "Gulf Dealer", "is_company": True})
        self.who("accountant").partner_id.parent_id = gulf
        for partner in (self.who("owner").partner_id, self.company.partner_id, gulf):
            with self.refused(UserError, OUTSIDE_ONLY):
                self.enter("purchasing", "GB00 EVIL 0002", partner=partner)
        account = self.enter("purchasing", "GB00 HARR 0016")
        with self.refused(UserError, OUTSIDE_ONLY):
            account.with_user(purchasing).write({"partner_id": self.who("purchasing").partner_id.id})
        with self.refused(UserError, OUTSIDE_ONLY):
            self.company_account.with_user(purchasing).write({"acc_number": "GB00 EVIL 0003"})
        # A vendor Purchasing has just made in Contacts, and a customer with no user: outside contacts. The supplier rank
        # is no test, for whoever writes contacts can raise it.
        vendor = self.env["res.partner"].with_user(purchasing).create({"name": "Fresh Vendor", "is_company": True})
        self.assertTrue(self.enter("purchasing", "GB00 FRSH 0001", partner=vendor))
        self.assertTrue(self.enter("purchasing", "GB00 NORT 0002", partner=self.dealer))
        # The Accountant, who pays, still enters no account: Odoo's access lines, this module adds none for that group.
        with self.assertRaises(AccessError):
            self.enter("accountant", "GB00 HARR 0020")

    def test_a_refused_account_is_not_written(self):
        # Odoo's import of an electronic invoice catches the refusal, notes it on the bill and goes on
        # (account_edi_ubl_cii/models/account_edi_common.py, `_import_partner_bank`), with no savepoint: nothing rolls back
        # what was written before it.
        with suppress(UserError):
            self.enter("purchasing", "GB00 EVIL 0004", partner=self.company.partner_id)
        self.env.flush_all()
        self.assertFalse(self.env["res.partner.bank"].with_context(active_test=False).search(
            [("sanitized_acc_number", "=", "GB00EVIL0004")]))

    def test_whoever_has_no_right_on_accounts_learns_nothing_from_the_refusal(self):
        # An outside person with a portal sign-in may not read who is a user or a company here.
        _dealer, person = self.portal_dealer("guard_portal_names")
        Bank = self.env["res.partner.bank"].with_user(person.user_ids)
        for partner in (self.company.partner_id, self.who("owner").partner_id, self.supplier):
            account = self.enter("admin", "GB00 NAME %s" % partner.id, partner=partner)
            with self.subTest(partner=partner.name):
                with self.assertRaises(AccessError) as created:
                    Bank.create({"acc_number": "X", "partner_id": partner.id})
                with self.assertRaises(AccessError) as written:
                    account.with_env(Bank.env).write({"acc_number": "X"})
                for caught in (created, written):
                    self.assertNotIn(OUTSIDE_ONLY, str(caught.exception))

    def test_odoobot_untrusts_as_the_module_asks(self):
        # Odoo lets OdooBot trust and un-trust only while tests run (account/models/res_partner_bank.py, `_user_can_trust`).
        bot = self.env.ref("base.user_root")
        self.trusted.with_user(self.who("owner")).unlink()
        with patch.dict(config.options, {"test_enable": False}):
            self.assertFalse(config["test_enable"], "the scene: as in production")
            self.trusted.with_user(bot).action_unarchive()
            self.other_trusted.with_user(bot).write({"acc_number": "GB00 LUMS 0002"})
            with self.refused(UserError, "You do not have the rights to trust or un-trust accounts"):
                self.untrusted.with_user(bot).write({"allow_out_payment": True})
        self.assertEqual((self.trusted.active, self.trusted.allow_out_payment), (True, False))
        self.assertEqual((self.other_trusted.acc_number, self.other_trusted.allow_out_payment), ("GB00 LUMS 0002", False))

    def test_the_administrator_enters_and_trusts_in_one_step(self):
        account = self.enter("admin", "GB00 HARR 0017", allow_out_payment=True)
        self.assertTrue(account.allow_out_payment, "Settings is not bound by the rule")

    def test_the_companys_own_accounts_follow_odoos_right_alone(self):
        # The company's account receives money: Odoo trusts it when a user with the right makes a bank journal
        # (account/models/account_journal.py, `create`), and an untrusted one would stop the Accountant's customer invoices
        # (account/models/account_move.py, `_post`, the check of the company's bank account).
        owner, accountant = self.who("owner"), self.who("accountant")
        self.company_account.sudo().action_archive()
        journal = self.env["account.journal"].with_user(owner).create({
            "name": "Second bank", "type": "bank", "code": "BNK9", "bank_acc_number": "GB00 OWN0 0002",
        })
        self.assertTrue(journal.bank_account_id.allow_out_payment)
        self.assertEqual(journal.bank_account_id.vinsetra_entered_by_id, owner)
        invoice = self._create_invoice(move_type="out_invoice", partner_id=self.dealer.id,
                                       invoice_line_ids=[self._prepare_invoice_line(price_unit=100.0)])
        self.assertEqual(invoice.partner_bank_id, journal.bank_account_id)
        invoice.with_user(accountant).action_post()
        self.assertEqual(invoice.state, "posted")
        # The same right in Contacts: the Owner enters a company account trusted, or trusts one they entered.
        entered_trusted = self.enter("owner", "GB00 OWN0 0003", partner=self.company.partner_id, allow_out_payment=True)
        self.assertTrue(entered_trusted.allow_out_payment)
        entered = self.enter("owner", "GB00 OWN0 0004", partner=self.company.partner_id)
        self.assertEqual(entered.vinsetra_editor_ids, owner)
        entered.with_user(owner).write({"allow_out_payment": True})
        self.assertTrue(entered.allow_out_payment)

    def test_a_bank_journal_does_not_lend_its_trust_to_a_suppliers_account(self):
        # While Odoo creates an account, a bank journal linked in the same call trusts it before the account's people are
        # written (account/models/account_journal.py, `write`, `_user_can_trust`). Before that, the journal refuses an account
        # whose holder is not its company (the same `write`, "mismatch"), and the whole call rolls back.
        with self.refused(UserError, "mismatch"):
            self.enter("owner", "GB00 HARR 0120", journal_id=[Command.link(self.bank_journal.id)])
        self.assertFalse(self.env["res.partner.bank"].search([("acc_number", "=", "GB00 HARR 0120")]))

    def test_an_account_moved_off_the_companys_contact_needs_another_person(self):
        # The company's own accounts follow Odoo's right only while they stay there: one write that moves such an account
        # to a supplier and trusts it is refused, whoever entered it.
        owner = self.who("owner")
        account = self.enter("owner", "GB00 OWN0 0010", partner=self.company.partner_id)
        for moved in (account, self.company_account):
            with self.refused(UserError, TWO_PEOPLE):
                moved.with_user(owner).write({"partner_id": self.supplier.id, "allow_out_payment": True})
            self.assertEqual((moved.partner_id, moved.allow_out_payment), (self.company.partner_id, False))
        # Moved first and trusted after, the same.
        account.with_user(owner).write({"partner_id": self.supplier.id})
        with self.refused(UserError, TWO_PEOPLE):
            account.with_user(owner).write({"allow_out_payment": True})

    def test_a_paid_to_account_keeps_its_holder_name_when_its_partner_changes(self):
        # The holder name is computed from the partner (base/models/res_bank.py, `_compute_account_holder_name`); the
        # account of a payment that sent money keeps the name the bank reads.
        owner, purchasing = self.who("owner"), self.who("purchasing")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.assertIn(payment.state, SENT)
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        self.trusted.with_user(purchasing).write({"partner_id": self.other_supplier.id})
        self.assertEqual((self.trusted.partner_id, self.trusted.acc_holder_name), (self.other_supplier, "Harrow Rotors"))
        # An account no such payment names takes its new partner's name, as in Odoo.
        self.untrusted.with_user(purchasing).write({"partner_id": self.other_supplier.id})
        self.assertEqual(self.untrusted.acc_holder_name, "Lumsden Cells")

    def test_a_contacts_new_name_leaves_its_trusted_and_paid_to_accounts_alone(self):
        # Odoo copies a contact's new name onto the holder name of its accounts that bore the old one, as superuser
        # (base/models/res_partner.py, `write`). As a change of where the money goes it would refuse the rename of a
        # supplier with a paid payment, and un-trust a trusted account; neither happens.
        owner, purchasing = self.who("owner"), self.who("purchasing")
        payment = self.payment("accountant", self.trusted)
        payment.action_post()
        self.trusted.with_user(owner).write({"allow_out_payment": False})
        self.supplier.with_user(purchasing).write({"name": "Harrow Rotors Ltd"})
        self.assertEqual(self.supplier.name, "Harrow Rotors Ltd")
        self.assertEqual(self.trusted.acc_holder_name, "Harrow Rotors", "a payment sent money to it")
        # An untrusted account no payment names follows, and the renamer joins its people.
        self.assertEqual(self.untrusted.acc_holder_name, "Harrow Rotors Ltd")
        self.assertEqual(self.untrusted.vinsetra_entered_by_id, purchasing)
        # A trusted account keeps its name and its trust, and is paid as before.
        self.other_supplier.with_user(purchasing).write({"name": "Lumsden Cells Ltd"})
        self.assertEqual((self.other_trusted.acc_holder_name, self.other_trusted.allow_out_payment), ("Lumsden Cells", True))
        paid = self.payment("accountant", self.other_trusted, partner=self.other_supplier)
        paid.action_post()
        self.assertIn(paid.state, SENT)

    def test_the_companys_own_accounts_follow_its_new_name(self):
        # Customers pay to them, and the QR code of an invoice shows the holder (account_qr_code_sepa/models/res_bank.py).
        self.company_account.with_user(self.who("owner")).write({"allow_out_payment": True})
        self.assertEqual(self.company_account.acc_holder_name, self.company.name)
        self.company.with_user(self.who("admin")).write({"name": "Renamed Ltd"})
        self.assertEqual((self.company_account.acc_holder_name, self.company_account.allow_out_payment), ("Renamed Ltd", True))

    def test_purchasing_moves_no_contact_of_a_company_with_users(self):
        # The scope of outside contacts is read when an account is written; Purchasing writes contacts, and Odoo
        # guards only internal users' contacts, so a dealer's portal contact taken out, the dealer's account entered and
        # the contact put back would get round it.
        purchasing, owner = self.who("purchasing"), self.who("owner")
        dealer = self.env["res.partner"].create({"name": "Portal Dealer", "is_company": True, "customer_rank": 1})
        portal = new_test_user(self.env, login="guard_portal", groups="base.group_portal")
        portal.partner_id.parent_id = dealer
        with self.refused(UserError, MOVES_OUTSIDE_ONLY):
            portal.partner_id.with_user(purchasing).write({"parent_id": False})
        # A company's list of contacts moves them too: out of the dealer, or out of it into another company.
        for partner, command in ((dealer, Command.unlink(portal.partner_id.id)), (dealer, Command.clear()),
                                 (dealer, Command.set([])), (self.supplier, Command.link(portal.partner_id.id))):
            with self.refused(UserError, MOVES_OUTSIDE_ONLY):
                partner.with_user(purchasing).write({"child_ids": [command]})
        self.assertEqual(portal.partner_id.parent_id, dealer)
        with self.refused(UserError, OUTSIDE_ONLY):
            self.enter("purchasing", "GB00 PORT 0001", partner=dealer)
        # A contact under the company, which moved out would be an outside contact.
        clerk = self.env["res.partner"].create({"name": "Clerk", "parent_id": self.company.partner_id.id})
        with self.refused(UserError, MOVES_OUTSIDE_ONLY):
            clerk.with_user(purchasing).write({"parent_id": False})
        # Nor made a company of its own for a moment, which would take it out of the company it stays under.
        for vals in ({"is_company": True}, {"company_type": "company"}):
            with self.refused(UserError, MOVES_OUTSIDE_ONLY):
                clerk.with_user(purchasing).write(vals)
        # Outside contacts move as before, and "Contact / Creation" moves any.
        person = self.env["res.partner"].with_user(purchasing).create({"name": "Sales person", "parent_id": self.supplier.id})
        person.with_user(purchasing).write({"parent_id": self.other_supplier.id})
        self.assertEqual(person.parent_id, self.other_supplier)
        self.supplier.with_user(purchasing).write({"child_ids": [Command.link(person.id)]})
        self.assertEqual(person.parent_id, self.supplier)
        portal.partner_id.with_user(owner).write({"parent_id": False})
        self.assertFalse(portal.partner_id.parent_id)

    def test_a_company_sent_with_a_fraction_is_a_move(self):
        # 26.0 equals 26 in Python, and Odoo stores no company for it (orm/fields_relational.py, `convert_to_cache`): the
        # contact would leave its company unseen.
        dealer, person = self.portal_dealer("guard_portal_fraction")
        with self.refused(UserError, MOVES_OUTSIDE_ONLY):
            person.with_user(self.who("purchasing")).write({"parent_id": float(dealer.id)})
        # Odoo writes the contacts of a list as the user of the request (orm/fields_relational.py, `_check_sudo_commands`),
        # which in a test is the superuser unless the test says otherwise.
        purchasing = self.env(user=self.who("purchasing"))
        transaction = self.env.transaction
        default_env, transaction.default_env = transaction.default_env, purchasing
        try:
            with self.refused(UserError, MOVES_OUTSIDE_ONLY):
                dealer.with_env(purchasing).write(
                    {"child_ids": [Command.update(person.id, {"parent_id": float(dealer.id)})]})
        finally:
            transaction.default_env = default_env
        self.assertEqual(person.parent_id, dealer)

    def test_a_salesperson_moves_contacts_as_before(self):
        # Who writes contacts and may not write bank accounts gains nothing by a move, and is not bound.
        group = self.env["res.groups"].create({"name": "Writes contacts"})
        self.env["ir.model.access"].create({
            "name": "contacts", "model_id": self.env["ir.model"]._get_id("res.partner"), "group_id": group.id,
            "perm_read": True, "perm_write": True, "perm_create": True})
        sales = new_test_user(self.env, login="guard_sales", groups="base.group_user", company_id=self.company.id,
                              company_ids=[Command.set(self.company.ids)])
        sales.group_ids = [Command.link(group.id)]
        dealer, person = self.portal_dealer("guard_portal_sales")
        person.with_user(sales).write({"parent_id": False})
        self.assertFalse(person.parent_id)

    def test_purchasing_changes_no_bank_through_an_account(self):
        # Bank name and BIC on an account write the bank itself (base/models/res_bank.py, related fields, readonly=False),
        # so they change every account at that bank; Purchasing may not write banks (base access lines).
        bank = self.env["res.bank"].create({"name": "Fenwick Bank", "bic": "FENWGB22"})
        account = self.enter("purchasing", "GB00 FENW 0001", bank_id=bank.id)
        with self.assertRaises(AccessError):
            account.with_user(self.who("purchasing")).write({"bank_bic": "EVILGB22"})
        with self.assertRaises(AccessError):
            account.with_user(self.who("purchasing")).write({"bank_name": "Evil Bank"})
        self.assertEqual((bank.name, bank.bic), ("Fenwick Bank", "FENWGB22"))

    def order(self, role, amount):
        return self.env["purchase.order"].with_user(self.who(role)).create({
            "partner_id": self.supplier.id,
            "order_line": [Command.create({"name": "Rotors", "product_id": self.product_a.id, "product_qty": 1.0,
                                           "price_unit": amount, "tax_ids": [Command.clear()]})],
        })

    def test_supplier_records_does_not_approve_orders_above_the_limit(self):
        # The limit in this test is 1,000.00: Odoo asks from the amount on (purchase/models/purchase_order.py,
        # `_approval_allowed`, `<`), so the amount stands 0.01 above it.
        self.company.write({"po_double_validation": "two_step", "po_double_validation_amount": 1000.01})
        self.assertFalse(self.who("purchasing").has_group("purchase.group_purchase_manager"))
        at_limit = self.order("purchasing", 1000.0)
        at_limit.button_confirm()
        self.assertEqual(at_limit.state, "purchase", "an order of the limit itself needs nobody")
        above = self.order("purchasing", 1000.01)
        above.button_confirm()
        self.assertEqual(above.state, "to approve")
        above.button_approve()
        self.assertEqual(above.state, "to approve", "Odoo leaves out, without an error, what the user may not approve")
        with self.refused(UserError, "Only a purchase manager can approve"):
            above.write({"state": "purchase"})
        above.with_user(self.who("owner")).button_approve()
        self.assertEqual(above.state, "purchase")
        # Why "Supplier records" exists: a Purchase administrator, who may write contacts too, passes the limit alone.
        alone = self.order("purchase_admin", 1000.01)
        alone.button_confirm()
        self.assertEqual(alone.state, "purchase")

    def test_supplier_records_is_what_writes_contacts_and_accounts(self):
        # Each of the group's three access lines: with it Purchasing makes a supplier, its account and its price, without it a
        # Purchase user does none of them. A Purchase administrator enters accounts by the module's other line.
        vendor = self.env["res.partner"].with_user(self.who("purchasing")).create({"name": "New Vendor", "is_company": True})
        vendor.write({"phone": "+44 20 7946 0000"})
        self.assertTrue(self.enter("purchasing", "GB00 NEWV 0001", partner=vendor))
        with self.assertRaises(AccessError):
            self.env["res.partner"].with_user(self.who("buyer")).create({"name": "Another Vendor"})
        with self.assertRaises(AccessError):
            vendor.with_user(self.who("buyer")).write({"phone": "+44 20 7946 0001"})
        with self.assertRaises(AccessError):
            self.enter("buyer", "GB00 NEWV 0002", partner=vendor)
        price = {"partner_id": vendor.id, "product_tmpl_id": self.product_a.product_tmpl_id.id, "price": 12.5}
        agreed = self.env["product.supplierinfo"].with_user(self.who("purchasing")).create(price)
        agreed.write({"price": 12.0})
        with self.assertRaises(AccessError):
            self.env["product.supplierinfo"].with_user(self.who("buyer")).create(price)
        with self.assertRaises(AccessError):
            agreed.with_user(self.who("buyer")).write({"price": 13.0})
        # The menu of that list, which Odoo shows a Purchase administrator only.
        menu = self.env.ref("vinsetra_account_bank_guard.menu_vendor_pricelists_supplier_records")
        shown = {role: menu.id in self.env["ir.ui.menu"].with_user(self.who(role))._visible_menu_ids()
                 for role in ("purchasing", "buyer", "purchase_admin")}
        self.assertEqual(shown, {"purchasing": True, "buyer": False, "purchase_admin": False})
        with self.assertRaises(AccessError):
            vendor.with_user(self.who("purchasing")).unlink()
        self.assertTrue(self.enter("purchase_admin", "GB00 NEWV 0003", partner=vendor))
        with self.refused(UserError, OUTSIDE_ONLY):
            self.enter("purchase_admin", "GB00 EVIL 0004", partner=self.company.partner_id)

    def portal_dealer(self, login):
        dealer = self.env["res.partner"].create({"name": "Portal Dealer", "is_company": True, "customer_rank": 1})
        portal = new_test_user(self.env, login=login, groups="base.group_portal")
        portal.partner_id.parent_id = dealer
        return dealer, portal.partner_id

    def test_purchasing_takes_no_contact_into_a_new_contact(self):
        # A contact made with a list of contacts takes them from their company, as a write of that list does.
        dealer, person = self.portal_dealer("guard_portal_new")
        with self.refused(UserError, MOVES_OUTSIDE_ONLY):
            self.env["res.partner"].with_user(self.who("purchasing")).create(
                {"name": "Holding", "is_company": True, "child_ids": [Command.link(person.id)]})
        self.assertEqual(person.parent_id, dealer)
        with self.refused(UserError, OUTSIDE_ONLY):
            self.enter("purchasing", "GB00 PORT 0002", partner=dealer)

    def test_purchasing_writes_no_contacts_commercial_entity(self):
        # The scope reads the account's contact's commercial entity, a stored field computed from `parent_id` and
        # `is_company` (base/models/res_partner.py, `_compute_commercial_partner`): written by hand, it would name another.
        dealer, person = self.portal_dealer("guard_portal_entity")
        with self.refused(UserError, DERIVED):
            dealer.with_user(self.who("purchasing")).write({"commercial_partner_id": self.supplier.id})
        with self.refused(UserError, DERIVED):
            self.env["res.partner"].with_user(self.who("purchasing")).create(
                {"name": "Branch", "parent_id": dealer.id, "commercial_partner_id": self.supplier.id})
        with self.refused(UserError, OUTSIDE_ONLY):
            self.enter("purchasing", "GB00 PORT 0004", partner=dealer)
