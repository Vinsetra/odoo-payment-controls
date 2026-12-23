"""The judgment, the hold, the approval and the requests, each checked as the narrowest user who does the step.

The roles are those of a small company: the Accountant posts and pays the bills, the Owner is the approver; beside them a
second person with the Owner's accounting rights, an administrator who holds Settings, and a person with Access Rights but
no Settings, whom Odoo lets write a company. The test's own env is Odoo's accountman, who holds Settings
(account/tests/common.py, `get_default_groups`): it sets the scene and is never the user under test.

The limit is 1000 in the test company's currency.
"""

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from odoo import SUPERUSER_ID, Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.vinsetra_payment_approval import post_init_hook, uninstall_hook
from odoo.addons.vinsetra_payment_approval.models.common import APPROVE_TYPE
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged

ROLES = {
    "accountant": "base.group_user,account.group_account_invoice",
    "owner": "base.group_user,base.group_partner_manager,account.group_account_manager,"
             "account.group_validate_bank_account",
    "owner_two": "base.group_user,base.group_partner_manager,account.group_account_manager,"
                 "account.group_validate_bank_account",
    "admin": "base.group_user,base.group_system,account.group_account_manager",
    # "Access Rights" without Settings: Odoo lets this group write a company (base/security/ir.model.access.csv,
    # access_res_company_group_erp_manager), so only the module keeps the rules from it.
    "rights": "base.group_user,base.group_erp_manager,account.group_account_manager",
}
SENT = ("in_process", "paid")
LIMIT = 1000.0
HELD = "is held"
MATCH = "cannot be matched with bill"
APPROVER_ONLY = "approves the payments of"
YOU_POSTED = "so another person must approve its payment"
NOT_WAITING = "does not wait for a payment approval"
KEEPS = "stays with the approver until the payment is approved"
BY_HAND_REQUEST = "Odoo asks for payment approvals itself"
BY_HAND = "cannot be set by hand"
DRAFT = "before the bill is posted"
NOT_LOWERED = "what it owes cannot be lowered"
CHANGED = "changed after you opened it"
BRANCH = "among the allowed companies"
BY_HAND_RELEASED = "whom the payment approval hold let a payment go to"
ADMIN_ONLY = "Only an administrator sets the payment approval limit"


@tagged("post_install", "-at_install")
class TestPaymentApproval(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.company_data["company"]
        cls.company = company
        cls.users = {
            role: new_test_user(cls.env, login=f"approval_{role}", groups=groups, company_id=company.id,
                                company_ids=[Command.set(company.ids)])
            for role, groups in ROLES.items()
        }
        company.write({"vinsetra_approval_limit": LIMIT, "vinsetra_approver_id": cls.users["owner"].id})
        Partner, Bank = cls.env["res.partner"], cls.env["res.partner.bank"]
        cls.supplier = Partner.create({"name": "Harrow Rotors", "is_company": True})
        cls.supplier_contact = Partner.create({"name": "Ann Harrow", "parent_id": cls.supplier.id})
        cls.other_supplier = Partner.create({"name": "Lumsden Cells", "is_company": True})
        # Trusted accounts, so that vinsetra_account_bank_guard, where it is installed, lets the payments through too.
        cls.accounts = {
            partner: Bank.create({"acc_number": f"GB00 TEST {index:04d}", "partner_id": partner.id,
                                  "allow_out_payment": True})
            for index, partner in enumerate((cls.supplier, cls.supplier_contact, cls.other_supplier))
        }
        cls.second_account = Bank.create({"acc_number": "GB00 TEST 0099", "partner_id": cls.supplier.id,
                                          "allow_out_payment": True})
        cls.bank_journal = cls.company_data["default_journal_bank"]
        cls.start = fields.Date.from_string("2026-03-02")

    # ---- helpers

    def who(self, role):
        return self.users[role]

    @contextmanager
    def refused(self, exception, text):
        """Odoo's assertRaises, which rolls the refused call back to a savepoint (odoo/tests/common.py, _assertRaises), and
        the message."""
        with self.assertRaises(exception) as caught:
            yield
        self.assertIn(text, str(caught.exception))

    def day(self, offset):
        return self.start + timedelta(days=offset)

    def draft(self, amount, offset, partner=None, role="accountant", move_type="in_invoice"):
        return self.env["account.move"].with_user(self.who(role)).create({
            "move_type": move_type,
            "partner_id": (partner or self.supplier).id,
            "invoice_date": self.day(offset),
            "invoice_line_ids": [Command.create({"name": "rotors", "quantity": 1.0, "price_unit": amount,
                                                 "tax_ids": [Command.clear()]})],
        })

    def bill(self, amount, offset, partner=None, role="accountant", move_type="in_invoice"):
        move = self.draft(amount, offset, partner=partner, role=role, move_type=move_type)
        move.action_post()
        return move

    def waits(self, bill):
        return bill.sudo()._vinsetra_approval_waits()

    def requests(self, bill, active=True):
        return self.env["mail.activity"].sudo().with_context(active_test=active).search([
            ("res_model", "=", "account.move"), ("res_id", "=", bill.id),
            ("activity_type_id", "=", self.env.ref(APPROVE_TYPE).id),
        ])

    def pay(self, bill, role="accountant"):
        wizard = self.env["account.payment.register"].with_user(self.who(role)).with_context(
            active_model="account.move", active_ids=bill.ids).create({"journal_id": self.bank_journal.id})
        return wizard._create_payments()

    def payment(self, role="accountant", partner=None, amount=100.0, post=True, **vals):
        partner = partner or self.supplier
        payment = self.env["account.payment"].with_user(self.who(role)).create({
            "payment_type": "outbound", "partner_type": "supplier", "partner_id": partner.id, "amount": amount,
            "journal_id": self.bank_journal.id, "partner_bank_id": self.accounts[partner].id, **vals,
        })
        if post:
            payment.action_post()
        return payment

    def payable(self, move):
        return move.line_ids.filtered(
            lambda line: line.account_id.account_type == "liability_payable" and not line.reconciled)

    def approve(self, bill, role="owner"):
        bill.with_user(self.who(role)).action_vinsetra_approve_payment()

    def set_rules(self, role="admin", **vals):
        self.company.with_user(self.who(role)).write(vals)

    # ---- the judgment

    def test_a_bill_above_the_limit_waits_for_the_owner(self):
        bill = self.bill(1500.0, 0)
        self.assertTrue(self.waits(bill))
        self.assertTrue(bill.vinsetra_approval_needed)
        self.assertEqual(bill.vinsetra_judged_total, 1500.0)
        self.assertEqual(bill.vinsetra_posted_by_id, self.who("accountant"))
        requests = self.requests(bill)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests.user_id, self.who("owner"))
        later = self.draft(1500.0, 0, partner=self.other_supplier)
        later.invoice_date_due = fields.Date.today() + timedelta(days=30)
        later.action_post()
        for request in (requests, self.requests(later)):
            self.assertEqual(request.date_deadline, fields.Date.context_today(bill), "on the approver's clock at once")
        self.assertNotIn(self.who("owner").partner_id, bill.message_partner_ids, "the approver is not made a follower")
        told = self.env["mail.message"].sudo().search([
            ("model", "=", "account.move"), ("res_id", "=", bill.id),
            ("partner_ids", "in", self.who("owner").partner_id.ids)])
        self.assertFalse(told, "Odoo's message of an assigned activity is not sent")

    def test_a_bill_at_the_limit_does_not_wait(self):
        self.assertFalse(self.waits(self.bill(1000.0, 0)))
        self.assertFalse(self.waits(self.bill(600.0, 0, partner=self.other_supplier)))
        self.assertFalse(self.waits(self.bill(400.0, 5, partner=self.other_supplier)), "600 + 400 is not above 1000")

    def test_a_split_bill_waits_and_holds_the_supplier(self):
        first = self.bill(600.0, 0)
        second = self.bill(600.0, 20)
        self.assertFalse(self.waits(first))
        self.assertTrue(self.waits(second))
        self.assertEqual(second.vinsetra_judged_total, 1200.0)
        with self.refused(ValidationError, HELD):
            self.pay(first)
        self.assertTrue(first.with_user(self.who("accountant")).vinsetra_payment_held)
        self.assertFalse(first.with_user(self.who("accountant")).vinsetra_payment_waiting)

    def test_the_period_is_thirty_days(self):
        self.bill(600.0, 0)
        self.assertFalse(self.waits(self.bill(600.0, 30)), "day 0 and day 30 are 31 days")
        self.bill(600.0, 0, partner=self.other_supplier)
        self.assertTrue(self.waits(self.bill(600.0, 29, partner=self.other_supplier)), "day 0 and day 29 are 30 days")

    def test_a_backdated_bill_counts_the_bills_dated_after_it(self):
        later = self.bill(600.0, 20)
        earlier = self.bill(600.0, 1)
        self.assertFalse(self.waits(later))
        self.assertTrue(self.waits(earlier))

    def test_a_batch_is_judged_in_date_order(self):
        later = self.draft(600.0, 5)
        earlier = self.draft(600.0, 1)
        (later | earlier).with_user(self.who("accountant")).action_post()
        self.assertFalse(self.waits(earlier))
        self.assertTrue(self.waits(later))

    def test_the_accountant_enters_cents_on_the_form(self):
        # The form sends the totals of the bill back, and Odoo then writes its amounts as the user: 0.1 + 0.2 as the computer
        # adds them, which is not the 0.3 it stores.
        with Form(self.env["account.move"].with_user(self.who("accountant")).with_context(
                default_move_type="in_invoice")) as form:
            form.partner_id = self.supplier
            form.invoice_date = self.day(0)
            for price in (0.1, 0.2):
                with form.invoice_line_ids.new() as line:
                    line.name = "washers"
                    line.price_unit = price
                    line.tax_ids.clear()
        self.assertEqual(form.record.amount_total, 0.3)
        with Form(form.record) as form, form.invoice_line_ids.edit(0) as line:
            line.price_unit = 1100.1
        self.assertEqual(form.record.amount_total, 1100.3)
        form.record.action_post()
        self.assertTrue(self.waits(form.record))

    def test_the_accountant_corrects_the_tax_of_a_draft(self):
        # The cents of a supplier's tax, typed over Odoo's on the form.
        draft = self.draft(900.0, 0)
        draft.invoice_line_ids.write({"tax_ids": [Command.set(self.company_data["default_tax_purchase"].ids)]})
        self.env.flush_all()
        before = draft.amount_total
        totals = draft.tax_totals
        totals["subtotals"][0]["tax_groups"][0]["tax_amount_currency"] += 0.02
        draft.with_user(self.who("accountant")).write({"tax_totals": totals})
        self.assertAlmostEqual(draft.amount_total, before + 0.02)
        draft.with_user(self.who("accountant")).action_post()
        self.assertTrue(self.waits(draft), "900 and 15% of tax are above 1000")
        with self.refused(UserError, BY_HAND):
            draft.with_user(self.who("accountant")).write({"amount_total": 100.0})
        # The amount the bill has, as the computer adds it up, is no other amount.
        draft.with_user(self.who("accountant")).write({"amount_total": draft.amount_total + 1e-9})

    def test_another_supplier_does_not_count_and_a_contact_does(self):
        self.bill(600.0, 0)
        self.assertFalse(self.waits(self.bill(600.0, 1, partner=self.other_supplier)))
        self.assertTrue(self.waits(self.bill(600.0, 2, partner=self.supplier_contact)))

    def test_a_credit_note_lowers_nothing(self):
        self.bill(800.0, 0, move_type="in_refund")
        self.assertTrue(self.waits(self.bill(1500.0, 1)))
        self.assertFalse(self.waits(self.bill(600.0, 2, partner=self.other_supplier)))
        refund = self.bill(600.0, 3, partner=self.other_supplier, move_type="in_refund")
        self.assertFalse(refund.vinsetra_judged_key, "a credit note is not judged")

    def test_without_a_limit_nothing_waits(self):
        waited = self.bill(1500.0, 0, partner=self.other_supplier)
        self.set_rules(vinsetra_approval_limit=0.0)
        self.assertFalse(self.waits(waited), "turning the limit off lets the bills that waited go")
        self.assertFalse(self.requests(waited), "and their requests go")
        bill = self.bill(1500.0, 0)
        self.assertFalse(self.waits(bill))
        self.assertFalse(bill.vinsetra_approval_needed)
        self.assertFalse(self.requests(bill))
        self.assertIn(self.pay(bill).state, SENT)

    def test_without_a_limit_an_approved_bill_is_paid_to_another_account(self):
        bill = self.bill(1500.0, 0)
        self.approve(bill)
        self.set_rules(vinsetra_approval_limit=0.0)
        payment = self.payment(amount=1500.0, partner_bank_id=self.second_account.id)
        (self.payable(payment.move_id) | self.payable(bill)).with_user(self.who("accountant")).reconcile()
        self.assertIn(bill.payment_state, ("paid", "in_payment"))

    def test_the_scheduled_posting_names_the_person_who_wrote_the_bill(self):
        bill = self.draft(1500.0, 0)
        bill.with_user(SUPERUSER_ID)._post(soft=False)
        self.assertEqual(bill.vinsetra_posted_by_id, self.who("accountant"))
        with self.refused(AccessError, YOU_POSTED):
            self.approve(self.bill(1500.0, 1, role="owner"))

    def test_the_copy_of_a_recurring_bill_names_the_person_behind_the_first(self):
        # The scheduled action posts the first bill of a monthly series, and Odoo makes the copy for the next month as the
        # superuser (account/models/account_move.py, `_copy_recurring_entries`): the copy's poster is the person behind the
        # first.
        first = self.draft(1500.0, 0, role="owner")
        first.with_user(self.who("owner")).write({"auto_post": "monthly"})
        first.with_user(SUPERUSER_ID)._post()
        copy = self.env["account.move"].search([("auto_post_origin_id", "=", first.id), ("id", "!=", first.id)])
        self.assertEqual(len(copy), 1)
        self.assertEqual(copy.create_uid.id, SUPERUSER_ID)
        copy.with_user(SUPERUSER_ID)._post()
        self.assertEqual(copy.state, "posted")
        self.assertEqual(copy.vinsetra_posted_by_id, self.who("owner"))
        with self.refused(AccessError, YOU_POSTED):
            self.approve(copy)

    def test_the_scheduled_posting_in_a_locked_period_names_the_last_writer(self):
        # Odoo's posting moves the date out of a locked period as the superuser before it posts (account/models/account_move.py,
        # `_post`): the person who last wrote the bill is taken before that.
        bill = self.draft(1500.0, 0)
        bill.with_user(self.who("owner")).write({"ref": "HR-77"})
        self.company.sudo().write({"purchase_lock_date": bill.date})
        bill.with_user(SUPERUSER_ID)._post()
        self.assertEqual(bill.state, "posted")
        self.assertEqual(bill.vinsetra_posted_by_id, self.who("owner"))
        with self.refused(AccessError, YOU_POSTED):
            self.approve(bill)

    # ---- the hold

    def test_pay_on_a_waiting_bill_is_refused_to_everybody(self):
        bill = self.bill(1500.0, 0)
        for role in ("accountant", "owner", "admin"):
            with self.subTest(role=role), self.refused(ValidationError, HELD):
                self.pay(bill, role)
        with self.refused(ValidationError, HELD):
            self.env["account.payment"].sudo().create({
                "payment_type": "outbound", "partner_type": "supplier", "partner_id": self.supplier.id,
                "amount": 100.0, "journal_id": self.bank_journal.id,
                "partner_bank_id": self.accounts[self.supplier].id,
            }).action_post()

    def test_several_held_payments_are_named_in_one_message(self):
        payments = self.payment(post=False) | self.payment(partner=self.other_supplier, post=False)
        self.bill(1500.0, 0)
        self.bill(1500.0, 0, partner=self.other_supplier)
        with self.assertRaises(ValidationError) as caught:
            payments.with_user(self.who("accountant")).action_post()
        message = str(caught.exception)
        self.assertEqual(message.count(HELD), 2, message)
        for supplier in (self.supplier, self.other_supplier):
            self.assertIn(supplier.name, message)

    def test_register_payment_names_every_held_payment_of_a_batch(self):
        # Pay on several bills of the list: the wizard makes all payments in one create, and Odoo writes the entry and the
        # state of each by itself (account/models/account_payment.py, `_generate_journal_entry`).
        third = self.env["res.partner"].create({"name": "Northfield Tools"})
        self.accounts[third] = self.env["res.partner.bank"].create({
            "acc_number": "GB00 TEST 0050", "partner_id": third.id, "allow_out_payment": True})
        bills = self.bill(1500.0, 0) | self.bill(100.0, 0, partner=self.other_supplier) | self.bill(1100.0, 0, partner=third)
        with self.assertRaises(ValidationError) as caught:
            self.pay(bills)
        lines = str(caught.exception).splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(all(line.startswith("Payment of ") for line in lines), "no number that goes with the refusal")
        for supplier in (self.supplier, third):
            self.assertTrue(any(HELD in line and supplier.name in line for line in lines), lines)
        for bill in bills.filtered(lambda bill: self.waits(bill)):
            self.approve(bill)
        payments = self.pay(bills)
        self.assertEqual(len(payments), 3)
        self.assertTrue(all(payment.state in SENT for payment in payments))

    def test_a_hold_names_the_approver_only_where_that_person_can_approve(self):
        waiting, small = self.bill(1500.0, 0), self.bill(100.0, 60)
        note = small.with_user(self.who("accountant")).vinsetra_approval_note
        self.assertIn("held until %s approves the payment of %s" % (self.who("owner").name, waiting.name), note)
        own = self.bill(1500.0, 0, partner=self.other_supplier, role="owner")
        neighbour = self.bill(100.0, 60, partner=self.other_supplier)
        note = neighbour.with_user(self.who("accountant")).vinsetra_approval_note
        self.assertIn("held by %s: the banner there says who" % own.name, note)
        self.assertNotIn(self.who("owner").name, note)
        with self.refused(ValidationError, "held by %s" % own.name):
            self.payment(partner=self.other_supplier)

    def test_vendor_payments_to_the_supplier_or_its_contact_are_held(self):
        self.bill(1500.0, 0)
        with self.refused(ValidationError, HELD):
            self.payment()
        with self.refused(ValidationError, HELD):
            self.payment(partner=self.supplier_contact)
        self.assertIn(self.payment(partner=self.other_supplier).state, SENT)

    def test_a_payment_held_for_the_holder_of_its_bank_account_names_the_supplier(self):
        # Asked of the hold itself: vinsetra_account_bank_guard, where it is installed, refuses such a payment first.
        bill = self.bill(1500.0, 0)
        payment = self.payment(
            partner=self.other_supplier, partner_bank_id=self.accounts[self.supplier].id, post=False)
        with self.refused(ValidationError, "%s. What waits is owed to %s" % (bill.name, self.supplier.name)):
            payment.sudo()._vinsetra_approval_hold()

    def test_a_person_who_joins_the_supplier_holds_it(self):
        # The lines of a bill made out to a person on their own carry that person; when the person is put under the
        # supplier, Odoo moves those lines and the bill to the supplier (account/models/partner.py, `write`), so the
        # bill holds the supplier. A check of Odoo's move, which the hold reads.
        person = self.env["res.partner"].create({"name": "Bo Harrow"})
        bill = self.bill(1500.0, 0, partner=person)
        person.with_user(self.who("owner_two")).write({"parent_id": self.supplier.id})
        self.assertEqual(bill.commercial_partner_id, self.supplier)
        with self.refused(ValidationError, HELD):
            self.payment(amount=10.0)

    def test_an_approved_bill_is_paid_only_to_the_approved_account(self):
        # The approval names the bill's recipient account (`vinsetra_approved_key`). A payment to another account is
        # refused whichever way it reaches the bill: a match, a link from either side, or the posting of a payment
        # linked to it.
        accountant = self.who("accountant")
        bill = self.bill(1500.0, 0)
        bill.with_user(accountant).write({"partner_bank_id": self.accounts[self.supplier].id})
        self.approve(bill)
        self.assertFalse(self.waits(bill))
        wrong = self.payment(amount=1500.0, partner_bank_id=self.second_account.id)
        with self.refused(ValidationError, HELD):
            (self.payable(wrong.move_id) | self.payable(bill)).with_user(accountant).reconcile()
        with self.refused(ValidationError, HELD):
            bill.with_user(accountant).write({"matched_payment_ids": [Command.link(wrong.id)]})
        with self.refused(ValidationError, HELD):
            wrong.with_user(accountant).write({"invoice_ids": [Command.link(bill.id)]})
        draft = self.payment(amount=1500.0, partner_bank_id=self.second_account.id, post=False)
        draft.with_user(accountant).write({"invoice_ids": [Command.link(bill.id)]})
        with self.refused(ValidationError, HELD):
            draft.with_user(accountant).action_post()
        right = self.payment(amount=1500.0)
        (self.payable(right.move_id) | self.payable(bill)).with_user(accountant).reconcile()
        self.assertIn(bill.payment_state, ("paid", "in_payment"))

    def test_an_approved_bill_is_paid_in_cash(self):
        accountant = self.who("accountant")
        cash = self.company_data["default_journal_cash"]
        bills = [self.bill(1500.0, 40 * index) for index in range(2)]
        for bill in bills:
            bill.with_user(accountant).write({"partner_bank_id": self.second_account.id})
            self.approve(bill)
        wizard = self.env["account.payment.register"].with_user(accountant).with_context(
            active_model="account.move", active_ids=bills[0].ids).create({"journal_id": cash.id})
        self.assertIn(wizard._create_payments().state, SENT)
        self.assertIn(bills[0].payment_state, ("paid", "in_payment"))
        # Typed by hand, a cash payment takes the supplier's first account, which the form does not show.
        typed = self.env["account.payment"].with_user(accountant).create({
            "payment_type": "outbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 1500.0,
            "journal_id": cash.id})
        self.assertFalse(typed.show_partner_bank_account)
        self.assertEqual(typed.partner_bank_id, self.accounts[self.supplier])
        typed.action_post()
        with self.refused(ValidationError, HELD):
            (self.payable(typed.move_id) | self.payable(bills[1])).with_user(accountant).reconcile()

    def test_a_payment_moved_to_the_held_supplier_is_refused(self):
        payment = self.payment(partner=self.other_supplier)
        self.assertEqual(payment.vinsetra_released_to, "%d,%d,%d,100 in %d,100" % (
            self.company.id, self.other_supplier.id, self.accounts[self.other_supplier].id, self.company.currency_id.id))
        self.bill(1500.0, 0)
        payment.action_draft()
        self.assertFalse(payment.vinsetra_released_to, "a payment back in draft forgets whom it was let go to")
        payment.write({"partner_id": self.supplier.id, "partner_bank_id": self.accounts[self.supplier].id})
        with self.refused(ValidationError, HELD):
            payment.action_post()

    def test_a_sent_payment_given_the_held_supplier_is_refused(self):
        payment = self.payment(partner=self.other_supplier)
        self.bill(1500.0, 0)
        with self.refused(ValidationError, HELD):
            payment.sudo().write({"partner_id": self.supplier.id, "partner_bank_id": self.accounts[self.supplier].id})

    def test_a_payment_out_by_its_own_lines_is_held(self):
        # Odoo makes the entry of a payment given its own lines and sets it in process in `create` itself
        # (account/models/account_payment.py, `create`, `_generate_journal_entry`), so the hold refuses the create.
        self.bill(1500.0, 0)
        payable = self.company_data["default_account_payable"]
        with self.refused(ValidationError, HELD):
            self.env["account.payment"].with_user(self.who("accountant")).create({
                "payment_type": "inbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": 100.0,
                "journal_id": self.bank_journal.id, "partner_bank_id": self.accounts[self.supplier].id,
                "line_ids": [
                    Command.create({"name": "bank", "account_id": self.bank_journal.default_account_id.id,
                                    "balance": -100.0, "partner_id": self.supplier.id}),
                    Command.create({"name": "payable", "account_id": payable.id, "balance": 100.0,
                                    "partner_id": self.supplier.id}),
                ],
            })

    def test_a_blocked_bill_still_holds_the_supplier(self):
        # Odoo's own block of a payment (account/models/account_move.py, `action_toggle_block_payment`) does not end the wait.
        bill = self.bill(1500.0, 0)
        bill.with_user(self.who("accountant")).action_toggle_block_payment()
        self.assertEqual(bill.payment_state, "blocked")
        self.assertTrue(self.waits(bill))
        with self.refused(ValidationError, HELD):
            self.payment()

    def test_a_payment_let_go_is_not_judged_again(self):
        payment = self.payment(amount=1500.0)
        self.bill(1500.0, 0)
        payment._check_vinsetra_supplier_hold()

    def test_a_payment_sent_before_the_bill_is_not_matched_with_it(self):
        payment = self.payment(amount=1500.0)
        bill = self.bill(1500.0, 0)
        with self.refused(ValidationError, MATCH):
            (self.payable(payment.move_id) | self.payable(bill)).with_user(self.who("accountant")).reconcile()
        refund = self.bill(500.0, 1, move_type="in_refund")
        (self.payable(refund) | self.payable(bill)).with_user(self.who("accountant")).reconcile()
        self.assertEqual(bill.payment_state, "partial")
        self.assertTrue(self.waits(bill), "a credit note settles part of the bill and the rest still waits")
        self.assertEqual(len(self.requests(bill)), 1)

    def test_a_payment_is_deleted_as_in_odoo(self):
        # Odoo deletes the entry first, then the payment (account/models/account_payment.py, `unlink`).
        accountant = self.who("accountant")
        for how, before in (
                ("sent", lambda payment: None),
                ("sent, its entry in draft", lambda payment: payment.move_id.button_draft()),
                ("in draft, its entry posted", lambda payment: payment.write({"state": "draft"})),
                ("reset to draft", lambda payment: payment.action_draft())):
            with self.subTest(how=how):
                payment = self.payment()
                before(payment)
                entry = payment.move_id
                payment.with_user(accountant).unlink()
                self.env.flush_all()
                self.assertFalse(payment.exists() or entry.exists())
        bill = self.bill(1500.0, 0)
        self.approve(bill)
        self.pay(bill).with_user(accountant).unlink()
        self.assertEqual(bill.payment_state, "not_paid")

    def test_a_sent_payment_is_recorded_again_when_its_journal_changes_its_currency(self):
        in_euro = self.env["account.journal"].create({
            "name": "Euro", "type": "bank", "code": "BEUR", "currency_id": self.setup_other_currency("EUR").id})
        accountant = self.who("accountant")
        moved, late = self.payment(), self.payment()
        moved.with_user(accountant).write({"journal_id": in_euro.id})
        self.assertEqual(moved.currency_id.name, "EUR", "the scene")
        self.assertEqual(moved.vinsetra_released_to, moved.sudo()._vinsetra_approval_hold_key())
        self.bill(1500.0, 0)
        moved.with_user(accountant).action_validate()
        self.assertEqual(moved.state, "paid", "marked paid, not judged again")
        with self.refused(ValidationError, HELD):
            late.with_user(accountant).write({"journal_id": in_euro.id})

    def test_the_payment_of_a_bill_settled_without_its_approval(self):
        # An approved and paid bill is reset to draft to correct its reference and posted again; later its payment is
        # corrected. The message says how to go on.
        accountant = self.who("accountant")
        bill = self.bill(1500.0, 0)
        self.approve(bill)
        payment = self.pay(bill)
        bill.with_user(accountant).button_draft()
        bill.with_user(accountant).write({"ref": "corrected"})
        bill.with_user(accountant).action_post()
        self.assertFalse(self.waits(bill), "the scene: the bill is paid")
        payment.with_user(accountant).action_draft()
        with self.refused(ValidationError, "Remove its match first"):
            payment.with_user(accountant).action_post()
        bill.with_user(accountant).js_remove_outstanding_partial(bill.line_ids.matched_debit_ids.id)
        self.assertTrue(self.waits(bill))
        self.approve(bill)
        payment.with_user(accountant).action_post()
        (self.payable(payment.move_id) | self.payable(bill)).with_user(accountant).reconcile()
        self.assertIn(bill.payment_state, ("paid", "in_payment"))

    def test_a_payment_with_no_entry_is_not_linked_to_a_waiting_bill(self):
        # Community gives a new payment an outstanding account (account/models/account_payment.py, `create`), but a draft
        # switched to a method line with none loses it (`_compute_outstanding_account_id`) and is posted with no journal entry
        # (`_generate_journal_entry`). Odoo marks a bill linked to such a payment paid (account/models/account_move.py,
        # `_compute_payment_state`, `matched_payment_ids`): the link is the match.
        accountant = self.who("accountant")
        manual = self.bank_journal.outbound_payment_method_line_ids[:1]
        by_hand = self.env["account.payment.method.line"].create({
            "name": "By hand", "payment_method_id": manual.payment_method_id.id, "journal_id": self.bank_journal.id})
        payment = self.payment(amount=1500.0, post=False)
        payment.with_user(accountant).write({"payment_method_line_id": by_hand.id})
        self.assertFalse(payment.outstanding_account_id)
        payment.with_user(accountant).action_post()
        self.assertFalse(payment.move_id)
        self.assertIn(payment.state, SENT)
        bill = self.bill(1500.0, 0)
        with self.refused(ValidationError, MATCH):
            bill.with_user(accountant).write({"matched_payment_ids": [Command.link(payment.id)]})
        with self.refused(ValidationError, MATCH):
            payment.with_user(accountant).write({"invoice_ids": [Command.link(bill.id)]})
        self.assertTrue(self.waits(bill))
        self.approve(bill)
        # A draft bill is not linked to it either while a limit is set. One linked while there was none is judged when it is
        # posted, and waits though Odoo calls it paid: it holds the supplier and is in the list of waiting bills.
        draft = self.draft(1500.0, 40)
        with self.refused(ValidationError, DRAFT):
            draft.with_user(accountant).write({"matched_payment_ids": [Command.link(payment.id)]})
        self.set_rules(vinsetra_approval_limit=0.0)
        draft.with_user(accountant).write({"matched_payment_ids": [Command.link(payment.id)]})
        self.set_rules(vinsetra_approval_limit=LIMIT)
        draft.with_user(accountant).action_post()
        self.assertIn(draft.payment_state, ("paid", "in_payment"))
        self.assertTrue(self.waits(draft))
        with self.refused(ValidationError, HELD):
            self.payment(amount=10.0)
        waiting = self.env["account.move"].with_user(accountant).search([("vinsetra_payment_waiting", "=", True)])
        self.assertEqual(waiting, draft)

    def test_a_credit_note_that_books_money_is_not_matched_with_a_waiting_bill(self):
        # A line of a credit note can name any account, a bank account too (account/models/account_move_line.py,
        # `_check_constrains_account_id_journal_id` checks no journal's accounts): such a credit note records money out.
        bill = self.bill(1500.0, 0)
        refund = self.env["account.move"].with_user(self.who("accountant")).create({
            "move_type": "in_refund", "partner_id": self.supplier.id, "invoice_date": self.day(1),
            "invoice_line_ids": [Command.create({
                "name": "rotors", "quantity": 1.0, "price_unit": 1500.0, "tax_ids": [Command.clear()],
                "account_id": self.bank_journal.default_account_id.id})],
        })
        refund.with_user(self.who("accountant")).action_post()
        with self.refused(ValidationError, MATCH):
            (self.payable(refund) | self.payable(bill)).with_user(self.who("accountant")).reconcile()
        self.assertTrue(self.waits(bill))

    def test_odoos_exchange_entry_of_an_allowed_match_is_let_through(self):
        # A bill of 3000 EUR in two parts (30% and 70%) at 1.5 EUR to one unit of the company's currency, and a credit note
        # of 900 EUR at 2: matched with the first part, which is then settled in EUR and not in the company's currency,
        # so Odoo books the difference in its exchange journal and matches it with the bill
        # (account/models/account_move_line.py, `_create_exchange_difference_moves`), whose second part still waits.
        eur = self.setup_other_currency("EUR", rates=[("2026-03-01", 1.5), ("2026-03-05", 2.0)])
        accountant = self.who("accountant")
        moves = self.env["account.move"].with_user(accountant).create([{
            "move_type": move_type, "partner_id": self.supplier.id, "invoice_date": self.day(offset),
            "currency_id": eur.id, "invoice_payment_term_id": self.pay_terms_b.id if move_type == "in_invoice" else False,
            "invoice_line_ids": [Command.create({"name": "rotors", "quantity": 1.0, "price_unit": amount,
                                                 "tax_ids": [Command.clear()]})],
        } for move_type, offset, amount in (("in_invoice", 0, 3000.0), ("in_refund", 5, 900.0))])
        moves.with_user(accountant).action_post()
        bill, refund = moves
        self.assertTrue(self.waits(bill))
        first = self.payable(bill).filtered(lambda line: eur.compare_amounts(line.amount_currency, -900.0) == 0)
        self.assertEqual(len(first), 1)
        (self.payable(refund) | first).with_user(accountant).reconcile()
        exchange = (first.matched_debit_ids | first.matched_credit_ids).exchange_move_id
        self.assertTrue(exchange, "Odoo made an exchange difference entry")
        self.assertEqual(exchange.journal_id, self.company.currency_exchange_journal_id)
        self.assertTrue(self.waits(bill), "the second part still waits")

    def test_a_credit_note_that_settles_the_bill_ends_the_wait(self):
        bill = self.bill(1500.0, 0)
        refund = self.bill(1500.0, 1, move_type="in_refund")
        (self.payable(refund) | self.payable(bill)).with_user(self.who("accountant")).reconcile()
        self.assertFalse(self.waits(bill))
        self.assertFalse(self.requests(bill), "the request goes with the wait")
        self.assertIn(self.payment().state, SENT)

    def test_a_payment_that_names_nobody_is_not_linked_to_a_waiting_bill(self):
        # Vendor is not a required field of the form of a payment (account/views/account_payment_view.xml). In cash, for
        # vinsetra_account_bank_guard refuses such a payment out of a bank. A payment that has lost its outstanding account, as
        # after a change of the journal in the form (`_compute_outstanding_account_id`), gets no journal entry, and the link
        # alone turns the bill to Paid.
        accountant, cash = self.who("accountant"), self.company_data["default_journal_cash"]
        Payment = self.env["account.payment"].with_user(accountant)

        def draft(entry, **vals):
            payment = Payment.create({"payment_type": "outbound", "partner_type": "supplier", "amount": 1500.0,
                                      "journal_id": cash.id, **vals})
            if not entry:
                payment.outstanding_account_id = False
            return payment

        for entry in (True, False):
            with self.subTest(entry=entry):
                bill = self.bill(1500.0, 0)
                linked = draft(entry, invoice_ids=[Command.link(bill.id)])
                with self.refused(ValidationError, MATCH):
                    linked.action_post()
                nameless = draft(entry)
                nameless.action_post()
                self.assertIn(nameless.state, SENT)
                self.assertEqual(bool(nameless.move_id), entry, "the scene")
                with self.refused(ValidationError, MATCH):
                    bill.with_user(accountant).write({"matched_payment_ids": [Command.link(nameless.id)]})
                with self.refused(ValidationError, MATCH):
                    nameless.write({"invoice_ids": [Command.link(bill.id)]})
                # Nor to a bill that does not wait: nobody can tell that the money went to its supplier.
                self.approve(bill)
                with self.refused(ValidationError, "nobody named"):
                    bill.with_user(accountant).write({"matched_payment_ids": [Command.link(nameless.id)]})

    def test_held_drafts_are_told_apart(self):
        self.bill(1500.0, 0)
        drafts = self.env["account.payment"].with_user(self.who("accountant")).create([
            {"payment_type": "outbound", "partner_type": "supplier", "partner_id": self.supplier.id, "amount": amount,
             "memo": memo, "journal_id": self.company_data["default_journal_cash"].id}
            for amount, memo in ((120.0, "HRW-1"), (340.0, False))])
        with self.assertRaises(ValidationError) as caught:
            drafts.action_post()
        self.assertNotIn("Draft Payment", str(caught.exception))
        for part in ("120.00", "(HRW-1)", "340.00"):
            self.assertIn(part, str(caught.exception))

    def test_a_receipt_without_a_supplier_is_paid_after_the_approval(self):
        accountant = self.who("accountant")
        cash = self.company_data["default_journal_cash"]
        receipt = self.env["account.move"].with_user(accountant).create({
            "move_type": "in_receipt", "invoice_date": self.day(0),
            "invoice_line_ids": [Command.create({"name": "fuel", "quantity": 1.0, "price_unit": 1500.0,
                                                 "tax_ids": [Command.clear()]})]})
        receipt.action_post()

        def pay():
            return self.env["account.payment.register"].with_user(accountant).with_context(
                active_model="account.move", active_ids=receipt.ids).create({"journal_id": cash.id})._create_payments()

        with self.refused(ValidationError, MATCH):
            pay()
        self.approve(receipt)
        self.assertIn(pay().state, SENT)
        self.assertIn(receipt.payment_state, ("paid", "in_payment"))

    def test_a_bill_is_not_made_with_a_payment_already_sent(self):
        accountant = self.who("accountant")

        def made_with(payment, amount):
            return self.env["account.move"].with_user(accountant).create({
                "move_type": "in_invoice", "partner_id": self.supplier.id, "invoice_date": self.day(0),
                "matched_payment_ids": [Command.link(payment.id)],
                "invoice_line_ids": [Command.create({"name": "rotors", "quantity": 1.0, "price_unit": amount,
                                                     "tax_ids": [Command.clear()]})]})

        own = self.payment(amount=1500.0)
        with self.refused(ValidationError, DRAFT):
            made_with(own, 1500.0)
        with self.refused(ValidationError, DRAFT):
            made_with(self.payment(amount=500.0, partner=self.other_supplier), 500.0)
        self.set_rules(vinsetra_approval_limit=0.0)
        self.assertEqual(made_with(own, 1500.0).matched_payment_ids, own, "without a limit it is as in Odoo")

    # ---- the supplier changes: a merge of contacts, a new parent company

    def merge(self, partners, dst, role="owner_two"):
        """Merge contacts, as somebody other than the approver, who could not approve the bills after it; the cache is emptied
        after it, for the merge writes by SQL."""
        self.env["base.partner.merge.automatic.wizard"].with_user(self.who(role)).create({
            "partner_ids": [Command.set(partners.ids)], "dst_partner_id": dst.id}).action_merge()
        self.env.invalidate_all()

    def test_a_merge_judges_the_open_bills_of_the_supplier_again(self):
        small = self.bill(300.0, 0)
        self.merge(self.supplier | self.other_supplier, self.other_supplier)
        self.assertEqual(small.commercial_partner_id, self.other_supplier)
        self.assertFalse(self.waits(small), "300 alone is under the limit, whoever the supplier is")
        self.assertIn(self.payment(partner=self.other_supplier).state, SENT)

    def test_a_merge_that_puts_the_sum_above_the_limit_asks_for_approval(self):
        first, second = self.bill(600.0, 0), self.bill(600.0, 1, partner=self.other_supplier)
        self.assertFalse(self.waits(first) or self.waits(second))
        self.merge(self.supplier | self.other_supplier, self.other_supplier)
        for bill in (first, second):
            self.assertTrue(self.waits(bill))
            self.assertEqual(bill.vinsetra_judged_total, 1200.0)
            self.assertEqual(self.requests(bill).user_id, self.who("owner"), "the approver is told")
            self.assertEqual(bill.vinsetra_posted_by_id, self.who("accountant"))
            self.assertIn("come to", bill.with_user(self.who("accountant")).vinsetra_approval_note)

    def test_an_approval_given_for_one_supplier_is_asked_again_for_another(self):
        merged, moved = self.bill(1500.0, 0), self.bill(1500.0, 0, partner=self.other_supplier)
        self.approve(merged)
        self.approve(moved)
        twin = self.env["res.partner"].create({"name": "Harrow Rotors Ltd", "is_company": True})
        self.merge(self.supplier | twin, twin)
        holding = self.env["res.partner"].create({"name": "Holding", "is_company": True})
        self.other_supplier.with_user(self.who("owner_two")).write({"is_company": False, "parent_id": holding.id})
        self.assertEqual((merged.commercial_partner_id, moved.commercial_partner_id), (twin, holding))
        for bill in (merged, moved):
            self.assertTrue(self.waits(bill))
            self.assertEqual(len(self.requests(bill)), 1)
            self.assertIn("supplier or bank account changed", bill.with_user(self.who("accountant")).vinsetra_approval_note)
            self.approve(bill)
            self.assertFalse(self.waits(bill))

    def test_a_new_parent_company_judges_the_open_bills_again(self):
        person = self.env["res.partner"].create({"name": "Bo Harrow"})
        small = self.bill(300.0, 0, partner=person)
        person.with_user(self.who("owner_two")).write({"parent_id": self.supplier.id})
        self.assertEqual(small.commercial_partner_id, self.supplier)
        self.assertFalse(self.waits(small))
        second = self.env["res.partner"].create({"name": "Cy Harrow"})
        large = self.bill(800.0, 1, partner=second)
        self.assertFalse(self.waits(large))
        second.with_user(self.who("owner_two")).write({"parent_id": self.supplier.id})
        self.assertTrue(self.waits(large), "300 + 800 of one supplier")
        self.assertEqual(len(self.requests(large)), 1)

    def joined(self, how):
        """An open bill of the supplier, and a contact with a bill of its own that comes under the supplier."""
        mover = self.who("owner_two")
        newcomer = self.env["res.partner"].create({"name": "Lumsden Works"})
        open_bill, other = self.bill(600.0, 0), self.bill(600.0, 5, partner=newcomer)
        self.assertFalse(self.waits(open_bill) or self.waits(other))
        how(self.supplier.with_user(mover), newcomer.with_user(mover))
        self.assertEqual(newcomer.commercial_partner_id, self.supplier)
        self.assertEqual((open_bill.vinsetra_judged_total, other.vinsetra_judged_total), (1200.0, 1200.0))
        self.assertTrue(self.waits(open_bill) and self.waits(other))
        self.assertEqual(self.requests(open_bill).user_id, self.who("owner"))
        self.assertFalse(open_bill.vinsetra_changed_by_ids, "nobody changed this bill")
        self.assertEqual(other.vinsetra_changed_by_ids, mover)

    def test_many_open_bills_are_not_read_again_for_each_other(self):
        # Four times each, whatever their number: before and after, and twice more because Odoo writes the contact's
        # commercial entity in a write of its own.
        person = self.env["res.partner"].create({"name": "Bo Harrow"})
        bills = [self.bill(100.0, offset, partner=person) for offset in range(6)]
        Move, read = type(self.env["account.move"]), []
        amount = Move._vinsetra_approval_amount

        def counting(move):
            read.append(move.id)
            return amount(move)

        with patch.object(Move, "_vinsetra_approval_amount", counting):
            person.with_user(self.who("owner_two")).write({"parent_id": self.supplier.id})
        self.assertEqual({bill: read.count(bill.id) for bill in bills}, dict.fromkeys(bills, 4))
        self.assertEqual([bill.vinsetra_judged_total for bill in bills], [600.0] * 6)

    def test_the_bills_of_the_company_a_contact_joins_are_judged_again(self):
        self.joined(lambda company, contact: contact.write({"parent_id": company.id}))

    def test_the_bills_of_a_company_that_takes_a_contact_are_judged_again(self):
        self.joined(lambda company, contact: company.write({"child_ids": [Command.link(contact.id)]}))

    def test_the_bills_of_the_company_over_a_former_company_are_judged_again(self):
        def join(company, contact):
            contact.sudo().write({"is_company": True, "parent_id": company.id})
            self.assertEqual(contact.commercial_partner_id, contact)
            contact.write({"is_company": False})
        self.joined(join)

    def test_a_contact_whose_bills_are_far_away_makes_no_bill_wait(self):
        free, second = self.bill(600.0, 0), self.bill(600.0, 1)
        self.approve(second)
        for name, offset in (("Dee Harrow", None), ("Eve Harrow", 200)):
            person = self.env["res.partner"].create({"name": name})
            if offset:
                self.bill(700.0, offset, partner=person)
            person.with_user(self.who("owner_two")).write({"parent_id": self.supplier.id})
            self.assertFalse(self.waits(free) or self.waits(second), name)
            self.assertEqual(free.vinsetra_judged_total, 600.0)

    def test_a_contact_taken_out_does_not_free_its_waiting_bill(self):
        # The second half of a split bill, made out to the supplier's contact; alone it is under the limit.
        first = self.env["res.partner"].create({"name": "Harrow Works"})
        self.bill(600.0, 0)
        half = self.bill(600.0, 1, partner=first)
        self.assertFalse(self.waits(half))
        first.with_user(self.who("owner")).write({"parent_id": self.supplier.id})
        self.assertTrue(self.waits(half))
        first.with_user(self.who("owner")).write({"parent_id": False})
        self.assertTrue(self.waits(half))

    def test_bills_posted_without_a_limit_are_not_judged_by_a_merge(self):
        self.set_rules(vinsetra_approval_limit=0.0)
        old = self.bill(1500.0, 0)
        self.set_rules(vinsetra_approval_limit=LIMIT)
        self.assertFalse(self.waits(old))
        self.merge(self.supplier | self.other_supplier, self.other_supplier)
        self.assertFalse(self.waits(old))

    def test_a_payment_sent_before_a_merge_is_not_judged_again(self):
        payment = self.payment()
        self.assertEqual(payment.state, "in_process")
        self.bill(1500.0, 0, partner=self.other_supplier)
        self.merge(self.supplier | self.other_supplier, self.other_supplier)
        self.assertEqual(payment.partner_id, self.other_supplier)
        payment.with_user(self.who("accountant")).action_validate()
        self.assertEqual(payment.state, "paid")
        with self.refused(ValidationError, HELD):
            self.payment(partner=self.other_supplier)

    # ---- the installation and the uninstallation

    def test_payments_sent_before_the_module_are_still_marked_paid(self):
        # As the module finds them at its installation: sent, and no record of whom the hold let them go to.
        payment = self.payment()
        self.assertEqual(payment.state, "in_process")
        self.env.flush_all()
        self.env.cr.execute("UPDATE account_payment SET vinsetra_released_to = NULL WHERE id = %s", [payment.id])
        self.env.invalidate_all()
        self.assertTrue(self.waits(self.bill(1500.0, 0)))
        with self.refused(ValidationError, HELD):
            payment.with_user(self.who("accountant")).action_validate()
        post_init_hook(self.env)
        payment.with_user(self.who("accountant")).action_validate()
        self.assertEqual(payment.state, "paid")

    def test_the_uninstallation_takes_the_requests_and_their_type_away(self):
        waiting, approved = self.bill(1500.0, 0), self.bill(1500.0, 0, partner=self.other_supplier)
        self.requests(approved).with_user(self.who("owner")).action_done()
        done = self.requests(approved, active=False)
        self.assertEqual((len(self.requests(waiting)), len(done)), (1, 1))
        kind = self.env.ref(APPROVE_TYPE)
        uninstall_hook(self.env)
        self.assertFalse(self.requests(waiting))
        self.assertTrue(done.exists(), "what was approved stays in the history")
        kind.unlink()
        self.assertFalse(kind.exists())

    # ---- the approval

    def test_the_owner_approves_and_the_bill_is_paid(self):
        self.supplier.name = "Harrow Rotors Co., Ltd."
        bill = self.bill(1500.0, 0)
        self.assertTrue(bill.with_user(self.who("owner")).vinsetra_can_approve)
        self.approve(bill)
        self.assertFalse(self.waits(bill))
        self.assertEqual(bill.vinsetra_approved_by_id, self.who("owner"))
        self.assertTrue(bill.vinsetra_approved_at)
        self.assertFalse(self.requests(bill))
        self.assertIn("Payment approved by", bill.message_ids[0].body)
        self.assertNotIn("..", bill.message_ids[0].body, "one full stop after a name that ends with one")
        self.assertIn(self.pay(bill).state, SENT)

    def test_the_history_names_what_the_bill_owes(self):
        # The amounts of the lines can differ from the total Odoo shows on the bill (`skip_invoice_sync`).
        bill = self.env["account.move"].with_user(self.who("accountant")).with_context(skip_invoice_sync=True).create({
            "move_type": "in_invoice", "partner_id": self.supplier.id, "invoice_date": self.day(0), "line_ids": [
                Command.create({"name": "rotors", "display_type": "product", "balance": 100.0, "price_unit": 100.0,
                                "quantity": 1.0, "tax_ids": [Command.clear()],
                                "account_id": self.company_data["default_account_expense"].id}),
                Command.create({"name": "stock", "display_type": "cogs", "balance": 4900.0, "tax_ids": [Command.clear()],
                                "account_id": self.company_data["default_account_expense"].id}),
                Command.create({"name": "owed", "display_type": "payment_term", "balance": -5000.0,
                                "date_maturity": self.day(30),
                                "account_id": self.company_data["default_account_payable"].id})]})
        bill.with_context(skip_invoice_sync=True).action_post()
        self.assertEqual(bill.amount_total, 100.0)
        self.approve(bill)
        self.assertIn("5,000.00", bill.message_ids[0].body)

    def test_only_the_approver_who_did_not_post_approves(self):
        bill = self.bill(1500.0, 0)
        for role in ("accountant", "owner_two", "admin"):
            with self.subTest(role=role), self.refused(AccessError, APPROVER_ONLY):
                self.approve(bill, role)
            self.assertFalse(bill.with_user(self.who(role)).vinsetra_can_approve)
        with self.refused(UserError, NOT_WAITING):
            self.approve(self.bill(100.0, 0, partner=self.other_supplier))
        own = self.bill(1500.0, 0, partner=self.other_supplier, role="owner")
        self.assertTrue(self.waits(own))
        self.assertFalse(self.requests(own), "no request to a person who may not approve")
        self.assertFalse(own.with_user(self.who("owner")).vinsetra_can_approve)
        self.assertIn("posted it", own.with_user(self.who("accountant")).vinsetra_approval_note)
        with self.refused(AccessError, YOU_POSTED):
            self.approve(own)

    def test_marking_the_request_done_approves(self):
        bill = self.bill(1500.0, 0)
        self.requests(bill).with_user(self.who("owner")).action_done()
        self.assertFalse(self.waits(bill))
        self.assertEqual(bill.vinsetra_approved_by_id, self.who("owner"))
        self.assertFalse(self.requests(bill))
        self.assertEqual(len(self.requests(bill, active=False)), 1, "Odoo keeps the done request, archived")

    def test_marking_the_request_done_is_refused_to_others(self):
        bill = self.bill(1500.0, 0)
        for role in ("accountant", "admin"):
            with self.subTest(role=role), self.refused(AccessError, APPROVER_ONLY):
                self.requests(bill).with_user(self.who(role)).action_done()
        self.assertTrue(self.waits(bill))
        self.assertEqual(len(self.requests(bill)), 1)

    def test_a_request_is_not_deleted_moved_reworded_or_archived(self):
        bill = self.bill(1500.0, 0)
        other = self.bill(100.0, 0, partner=self.other_supplier)
        todo = self.env.ref("mail.mail_activity_data_todo")
        for role in ("accountant", "owner", "admin"):
            request = self.requests(bill).with_user(self.who(role))
            for name, change in (
                ("delete", lambda: request.unlink()),
                ("archive", lambda: request.action_archive()),
                ("reassign", lambda: request.write({"user_id": self.who("accountant").id})),
                ("move", lambda: request.write({"res_id": other.id})),
                ("retype", lambda: request.write({"activity_type_id": todo.id})),
                ("reword", lambda: request.write({"summary": "Attach the scan of the contract"})),
                ("add a note", lambda: request.write({"note": "Nothing to pay"})),
            ):
                with self.subTest(role=role, change=name), self.refused(UserError, KEEPS):
                    change()
        request = self.requests(bill)
        self.assertEqual(request.user_id, self.who("owner"))
        request.with_user(self.who("owner")).write({"date_deadline": self.day(40)})

    def test_a_request_is_not_made_by_hand(self):
        bill = self.bill(100.0, 0)
        accountant = self.who("accountant")
        with self.refused(UserError, BY_HAND_REQUEST):
            bill.with_user(accountant).activity_schedule(APPROVE_TYPE, user_id=accountant.id)
        todo = bill.with_user(accountant).activity_schedule("mail.mail_activity_data_todo", user_id=accountant.id)
        with self.refused(UserError, BY_HAND_REQUEST):
            todo.write({"activity_type_id": self.env.ref(APPROVE_TYPE).id})

    def test_the_request_type_is_not_deleted_while_a_bill_waits(self):
        self.bill(1500.0, 0)
        with self.refused(UserError, KEEPS):
            self.env.ref(APPROVE_TYPE).with_user(self.who("admin")).unlink()

    def test_a_change_after_the_approval_needs_a_new_one(self):
        bill = self.bill(1500.0, 0)
        self.approve(bill)
        bill.with_user(self.who("accountant")).write({"partner_bank_id": self.second_account.id})
        self.assertTrue(self.waits(bill), "the approval was given for another bank account")
        self.assertEqual(self.requests(bill).user_id, self.who("owner"))
        self.assertIn("bank account changed", bill.with_user(self.who("accountant")).vinsetra_approval_note)
        with self.refused(ValidationError, HELD):
            self.pay(bill)
        self.approve(bill)
        self.assertIn(self.pay(bill).state, SENT)

    def test_a_change_after_posting_makes_a_small_bill_wait(self):
        bill = self.bill(100.0, 0)
        self.assertFalse(self.waits(bill))
        bill.sudo().with_context(skip_readonly_check=True).write({"invoice_date": self.day(3)})
        self.assertTrue(self.waits(bill))
        self.assertEqual(len(self.requests(bill)), 1)
        self.assertIn("changed after it was posted", bill.with_user(self.who("accountant")).vinsetra_approval_note)

    def test_more_decimals_or_a_new_code_of_the_currency_change_no_bill(self):
        small = self.bill(100.5, 0)
        approved = self.bill(1500.0, 0, partner=self.other_supplier)
        self.approve(approved)
        payment = self.payment()
        self.company.currency_id.write({"rounding": 0.001, "name": "XTS"})
        self.assertEqual(self.company.currency_id.decimal_places, 3)
        self.assertFalse(self.waits(small) or self.waits(approved))
        self.assertEqual(payment.vinsetra_released_to, payment.sudo()._vinsetra_approval_hold_key())
        self.assertIn(self.pay(approved).state, SENT)

    def test_the_button_approves_what_the_screen_showed(self):
        bill = self.bill(1500.0, 0)
        seen = bill.with_user(self.who("owner"))
        shown = seen.vinsetra_approval_shown
        self.assertTrue(shown)
        self.assertFalse(bill.with_user(self.who("accountant")).vinsetra_approval_shown)
        bill.with_user(self.who("accountant")).write({"partner_bank_id": self.second_account.id})
        with self.refused(UserError, CHANGED):
            seen.with_context(vinsetra_approval_shown=shown).action_vinsetra_approve_payment()
        seen.with_context(vinsetra_approval_shown=seen.vinsetra_approval_shown).action_vinsetra_approve_payment()
        self.assertFalse(self.waits(bill))

    def test_a_note_or_a_due_date_changes_nothing(self):
        bill = self.bill(1500.0, 0)
        self.approve(bill)
        bill.with_user(self.who("accountant")).write({"ref": "HR-78", "narration": "for the wings"})
        self.payable(bill).with_user(self.who("accountant")).write({"date_maturity": self.day(45)})
        self.assertFalse(self.waits(bill))
        self.assertFalse(bill.vinsetra_changed_by_ids)
        self.assertIn(self.pay(bill).state, SENT)

    def test_a_portal_user_still_reads_their_bill(self):
        bill = self.bill(1500.0, 0)
        portal = self.env["res.users"].sudo().with_context(no_reset_password=True).create({
            "name": "Harrow portal", "login": "approval_portal", "partner_id": self.supplier.id,
            "group_ids": [Command.set(self.env.ref("base.group_portal").ids)]})
        self.env.flush_all()
        self.env.invalidate_all()
        theirs = bill.with_user(portal)
        self.assertEqual(theirs.read(["name", "amount_total"])[0]["amount_total"], 1500.0)
        for records in (theirs, self.company.with_user(portal)):
            self.assertFalse([name for name in records.fields_get() if name.startswith("vinsetra_")])
            for name in ("vinsetra_approval_note", "vinsetra_payment_waiting", "vinsetra_approval_limit",
                         "vinsetra_approver_id"):
                if name in records._fields:
                    with self.subTest(name), self.assertRaises(AccessError):
                        records.read([name])

    def test_a_reset_to_draft_forgets_and_the_repost_is_judged_again(self):
        bill = self.bill(1500.0, 0)
        bill.with_user(self.who("accountant")).button_draft()
        self.assertFalse(bill.vinsetra_judged_key or bill.vinsetra_posted_by_id)
        self.assertFalse(self.requests(bill))
        self.assertIn(self.payment().state, SENT, "a draft bill holds nothing")
        bill.with_user(self.who("owner")).action_post()
        self.assertTrue(self.waits(bill))
        self.assertEqual(bill.vinsetra_posted_by_id, self.who("owner"))
        with self.refused(AccessError, YOU_POSTED):
            self.approve(bill)

    def test_an_approver_with_waiting_bills_is_archived_after_another_is_named(self):
        # Odoo deletes the activities of a user it archives (mail/models/res_users.py, `action_archive`).
        bill = self.bill(1500.0, 0)
        owner = self.who("owner").with_user(self.who("admin"))
        with self.refused(UserError, "name another approver"):
            owner.action_archive()
        self.set_rules(vinsetra_approver_id=self.who("owner_two").id)
        owner.action_archive()
        self.assertFalse(owner.active)
        self.assertEqual(self.requests(bill).user_id, self.who("owner_two"))

    def test_the_limit_and_the_approver_change_while_several_bills_are_open(self):
        waiting = [self.bill(1500.0, offset, partner=partner) for partner in (self.supplier, self.other_supplier)
                   for offset in (0, 60)]
        third = self.env["res.partner"].create({"name": "Third"})
        small = [self.bill(10.0, offset, partner=third) for offset in (-60, 30, 120)]
        self.env.flush_all()
        self.env.invalidate_all()
        self.set_rules(vinsetra_approver_id=self.who("owner_two").id)
        for bill in waiting:
            self.assertEqual(self.requests(bill).user_id, self.who("owner_two"))
        self.env.flush_all()
        self.env.invalidate_all()
        self.set_rules(vinsetra_approval_limit=0.0)
        self.assertFalse(any(self.waits(bill) or self.requests(bill) for bill in waiting + small))

    def test_an_archived_approver_is_no_approver(self):
        owner = self.who("owner").with_user(self.who("admin"))
        owner.action_archive()
        bill = self.bill(1500.0, 0)
        self.assertTrue(self.waits(bill))
        self.assertFalse(self.requests(bill))
        self.assertIn("the approver, is archived", bill.with_user(self.who("accountant")).vinsetra_approval_note)
        owner.action_unarchive()
        self.assertEqual(self.requests(bill).user_id, self.who("owner"), "asked when the approver is back")

    def test_an_approver_without_the_branch_is_asked_when_they_get_it(self):
        branch = self.env["res.company"].sudo().create({"name": "Branch", "parent_id": self.company.id})
        both = [Command.set((self.company | branch).ids)]
        clerk = new_test_user(self.env, login="approval_clerk", groups=ROLES["accountant"], company_id=branch.id,
                              company_ids=both)
        # Odoo gives a new branch its chart of accounts there (account/models/res_company.py, `create`).
        self.env.cr.precommit.run()
        bill = self.env["account.move"].with_user(clerk).with_company(branch).create({
            "move_type": "in_invoice", "partner_id": self.supplier.id, "invoice_date": self.day(0), "company_id": branch.id,
            "invoice_line_ids": [Command.create({"name": "rotors", "quantity": 1.0, "price_unit": 1500.0,
                                                 "tax_ids": [Command.clear()]})]})
        bill.action_post()
        self.assertTrue(self.waits(bill), "the parent's limit applies to the branch")
        self.assertFalse(self.requests(bill), "no request the approver could not open")
        self.assertIn(BRANCH, bill.vinsetra_approval_note)
        with self.refused(ValidationError, HELD):
            self.payment()
        self.who("owner").sudo().write({"company_ids": both})
        self.assertEqual(self.requests(bill).user_id, self.who("owner"))
        bill.with_user(self.who("owner")).with_context(
            allowed_company_ids=(self.company | branch).ids).action_vinsetra_approve_payment()
        self.assertFalse(self.waits(bill))

    def test_an_approver_who_cannot_open_bills_is_named_in_the_banner(self):
        outsider = new_test_user(self.env, login="approval_outsider", groups="base.group_user", company_id=self.company.id)
        self.set_rules(vinsetra_approver_id=outsider.id)
        bill = self.bill(1500.0, 0)
        self.assertTrue(self.waits(bill))
        self.assertFalse(self.requests(bill), "no request the approver could not open")
        self.assertIn("has no access to vendor bills", bill.with_user(self.who("accountant")).vinsetra_approval_note)
        outsider.with_user(self.who("admin")).write(
            {"group_ids": [Command.link(self.env.ref("account.group_account_invoice").id)]})
        self.assertEqual(self.requests(bill).user_id, outsider, "asked when the approver can open the bill")

    def test_a_new_approver_gets_the_requests(self):
        bill = self.bill(1500.0, 0)
        self.set_rules(vinsetra_approver_id=self.who("owner_two").id)
        self.assertEqual(self.requests(bill).user_id, self.who("owner_two"))
        with self.refused(AccessError, APPROVER_ONLY):
            self.approve(bill)
        self.approve(bill, "owner_two")
        self.assertFalse(self.waits(bill))

    def test_without_an_approver_a_bill_waits_with_no_request(self):
        self.set_rules(vinsetra_approver_id=False)
        bill = self.bill(1500.0, 0)
        self.assertTrue(self.waits(bill))
        self.assertFalse(self.requests(bill))
        self.assertIn("no approver is set", bill.with_user(self.who("accountant")).vinsetra_approval_note)
        with self.refused(ValidationError, HELD):
            self.pay(bill)

    # ---- the records and the settings

    def test_the_records_are_not_set_by_hand(self):
        bill = self.bill(100.0, 0)
        for env in (bill.with_user(self.who("admin")), bill.sudo()):
            with self.subTest(su=env.env.su), self.refused(UserError, BY_HAND):
                env.write({"vinsetra_approved_key": bill.sudo()._vinsetra_approval_given_key()})
        with self.refused(UserError, BY_HAND):
            self.env["account.move"].sudo().create({"move_type": "in_invoice", "vinsetra_approval_needed": True})
        made = self.env["account.move"].with_context(default_vinsetra_approved_key="x").create({
            "move_type": "in_invoice", "partner_id": self.supplier.id})
        self.assertFalse(made.vinsetra_approved_key, "a default_ key does not fill it")
        payment = self.payment(partner=self.other_supplier)
        with self.refused(UserError, BY_HAND_RELEASED):
            payment.sudo().write({"vinsetra_released_to": False})

    def test_only_an_administrator_sets_the_rules(self):
        for role in ("owner", "rights"):
            for vals in ({"vinsetra_approval_limit": 0.0}, {"vinsetra_approver_id": self.who("owner_two").id}):
                with self.subTest(role=role, vals=vals), self.refused(AccessError, ADMIN_ONLY):
                    self.set_rules(role, **vals)
        with self.refused(ValidationError, "cannot be below zero"):
            self.set_rules(vinsetra_approval_limit=-1.0)
        settings = Form(self.env["res.config.settings"].with_user(self.who("admin")))
        settings.vinsetra_approval_limit = 2000.0
        settings.save().execute()
        self.assertEqual(self.company.vinsetra_approval_limit, 2000.0)
        self.assertFalse(self.waits(self.bill(1500.0, 0)))

    def test_the_banner_after_the_limit_was_raised(self):
        # A new limit does not judge old bills again; the banner does not say that 1500 is above 5000.
        bill = self.bill(1500.0, 0)
        self.set_rules(vinsetra_approval_limit=5000.0)
        self.assertTrue(self.waits(bill))
        note = bill.with_user(self.who("accountant")).vinsetra_approval_note
        self.assertIn("when this bill was posted, above the limit of that time", note)
        self.assertNotIn("5,000", note)

    def test_a_receipt_without_a_supplier_waits_by_itself(self):
        receipt = self.env["account.move"].with_user(self.who("accountant")).create({
            "move_type": "in_receipt", "invoice_date": self.day(0),
            "invoice_line_ids": [Command.create({"name": "fuel", "quantity": 1.0, "price_unit": 1500.0,
                                                 "tax_ids": [Command.clear()]})]})
        receipt.action_post()
        self.assertFalse(receipt.partner_id)
        self.assertTrue(self.waits(receipt))
        self.assertTrue(receipt.vinsetra_payment_held)
        self.assertIn("no named supplier", receipt.vinsetra_approval_note)
        self.assertIn(self.payment().state, SENT, "it holds nobody but itself")
        self.approve(receipt)
        self.assertFalse(self.waits(receipt) or receipt.with_user(self.who("accountant")).vinsetra_payment_held)

    def test_the_list_filter_and_the_form(self):
        waiting = self.bill(1500.0, 0)
        # Forty days later: its own 30 days hold 100 only, and the supplier is held by the first bill.
        held = self.bill(100.0, 40, partner=self.supplier_contact)
        free = self.bill(100.0, 0, partner=self.other_supplier)
        Move = self.env["account.move"].with_user(self.who("accountant"))
        found = Move.search([("vinsetra_payment_waiting", "=", True)])
        self.assertIn(waiting, found)
        self.assertNotIn(held, found)
        others = Move.search([("vinsetra_payment_waiting", "=", False), ("id", "in", (waiting | held | free).ids)])
        self.assertEqual(others, held | free)
        self.assertTrue(held.with_user(self.who("accountant")).vinsetra_payment_held)
        self.assertFalse(free.with_user(self.who("accountant")).vinsetra_payment_held)
        self.assertIn("come to", waiting.with_user(self.who("accountant")).vinsetra_approval_note)
        self.assertIn(waiting.name, held.with_user(self.who("accountant")).vinsetra_approval_note)
        self.assertIn("action_vinsetra_approve_payment", Move.get_views([(False, "form")])["views"]["form"]["arch"])
        for name, shown in (("view_account_bill_filter", True), ("view_account_invoice_filter", False)):
            search = Move.get_views([(self.env.ref("account." + name).id, "search")])["views"]["search"]["arch"]
            self.assertEqual("vinsetra_waiting_approval" in search, shown, name)
