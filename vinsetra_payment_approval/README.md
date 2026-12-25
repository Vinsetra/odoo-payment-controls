# Vendor Payment Approval

A supplier whose bills come to more than a limit in any 30 days is paid only after the approver agrees, and the approver is never the person who posted the bill last or changed its supplier, date, amount or bank account after that.

The limit is on the supplier's bills together, not on one document, so a large bill split into several small ones is still noticed.

Odoo 19 Community. Depends on `account`. Licence LGPL-3.

## What Odoo Community does without it

- Nothing stands between a posted vendor bill and its payment. The person who posted the bill can press Pay.
- Purchase can ask for an approval of orders above an amount. A bill without an order escapes it, and so does an amount split over several orders.
- "(Un)Block Payment" on a bill is a switch that anybody who may write the bill can turn on and off, the person who posted it included. The history of the bill shows who switched it, but nobody else has to agree.

## What it adds

**The judgment.** When a vendor bill or purchase receipt is posted, Odoo adds up the posted bills of the same supplier in every 30-day period that contains the bill's date. If the largest of these sums is above the limit, the bill waits for approval. Bills already paid or approved count, and so do bills posted before the limit was set or the module installed. So once a supplier is above the limit, each further bill in those 30 days waits for its own approval, however small, and while it waits the bills already approved cannot be paid either.

A bill that was paid and then reset to draft still counts while the payment is matched with it. Cancel, Delete and a change of the amount remove the match, and the payment is then one without a bill. A receipt that names no supplier is judged by itself.

Amounts are compared in the company's currency. A bill in another currency counts at the higher of the rate typed on it and the company's rate for its date. If the journal entry of a bill owes the supplier more than the total shown on the bill, the larger amount counts.

**The hold.** While a bill of a supplier waits, no payment to that supplier leaves draft: not by Pay, and not by a payment entered by hand. A payment that was already sent to somebody else cannot be turned to that supplier or to their bank account, and one sent to the supplier cannot get another account or amount. A payment that names no vendor cannot be tied to a waiting bill, nor, while a limit is set, to any other bill that has a supplier. Pay in the list of bills and in the gear menu of a bill is refused too. Pay on the bills of several suppliers at once is refused as a whole if one of them is held, and the message names the held payments: leave those bills out and pay the others. A payment whose journal entry is posted counts as sent. This holds for every user, administrators and scheduled jobs included.

The hold cannot tell a payment still to be sent from one already made. While a bill of the supplier waits, a direct debit cannot be recorded as a payment, and an expense paid by the company that names that supplier as its Vendor cannot be posted.

**The match.** Odoo calls a payment and a bill matched when it has tied them together; that is what turns the bill to Paid. Only a credit note of the same supplier can be matched with a waiting bill. A payment sent earlier, an entry typed by hand and a bank statement line are refused, and so is a credit note with a line on a bank, cash, credit card or outstanding payments account, because it records money. A bill settled only by a payment, an entry or a credit note that is a draft itself is not paid yet, whatever Odoo shows on it. So a bill without approval waits again when its credit note is reset to draft, until the credit note is posted again or the approver agrees.

**A bill is matched only with payments that name its own supplier.** While a limit is set, a payment that names anybody else cannot be matched with the bill. Otherwise the bills of one supplier could be entered under several names. This also refuses a payment to a factoring company or to another contact who collects for the supplier.

**Post first, then pay.** Odoo lets a draft bill be paid from the list of bills. While a limit is set this is refused, because the bill has not been judged yet.

**The approval.** The approver gets an activity on the bill, dated the day it was made, and presses "Approve payment" on the bill or marks the activity done. Nobody else can. The activity stands in Odoo's Activities; no e-mail or message is sent. While the bill waits, the activity cannot be deleted or passed to another person; to pass it on, an administrator names another approver in the settings. The approver cannot approve a bill they were the last to post, or one whose supplier, date, amount or bank account they changed after that. A merge of contacts, a new parent company of the supplier and a new number on the bank account count as such changes. The approval is written in the bill's chatter with the amount and the supplier.

**The approval is given on what the approver saw.** The button refuses if the supplier, the date, the amount, the bank account or its number changed after the page was opened. If one of them changes later, the bill waits again, until it is changed back or approved anew. A change of the payment reference, the text of a line, its expense account or the due date is not noticed, before the approval or after it. Once a bill with a bank account on it is approved, no payment to another account can be matched with it. On a bill that names no account, or that needed no approval, the account of the payment is not compared. To pay an approved bill in cash or by check, use Pay on the bill: such a payment typed by hand takes the supplier's first bank account without showing it, and if the bill names another one, the match is refused.

**A posted bill stays what it is.** While a limit is set, the supplier of a posted bill cannot be changed, and what it owes cannot be lowered by a change of its lines. Reset the bill to draft, or match it with a credit note. A bill that is reset to draft loses its approval, even if nothing on it changes, and is judged again when it is posted. If a payment is still matched with it, its supplier and date stay locked until the match is removed. Neither a bill nor the credit note matched with it can be given to another supplier until then, and a posted or matched bill or credit note cannot move to another company, except between a company and its branches.

**A supplier who changes.** When contacts are merged, or a contact gets a parent company, the open bills are judged again with all the bills of the supplier they have now. So are the open bills that this supplier already had, where the newcomer's bills make their sum larger. If a bill was approved for one supplier and now belongs to another, the approval is asked again.

On the form a banner says why the bill waits and who can approve its payment. On the supplier's other open bills it names the bill that holds them. The Pay button is hidden while the supplier is held. The list in Invoicing > Vendors > Bills has the filter "Waiting for approval".

## Set up

1. Install the module. It holds nothing until a limit is set.
2. Open Settings > Invoicing > Vendor Payments > Payment approval. This takes a user with the Role "Administrator" who also has the right "Accounting / Administrator" (both on the user's tab Access Rights): Odoo shows these settings to nobody else.
3. Set the limit, in the company's currency, and the approver. The approver needs access to vendor bills, and should not be the person who posts them. A bill that the approver posted, or whose supplier, date, amount or bank account they changed after it was posted, waits until an administrator names another approver, or until somebody else resets the bill to draft and posts it.

Zero turns the approval off. It releases the waiting bills only while it is zero: when a limit is set again, those still unpaid wait again, whatever the new limit is.

A branch follows the limit and the approver of its parent company, and the bills of the parent and its branches are added up together. The approver needs every branch in the field Companies of their user (Settings > Users & Companies > Users, the tab Access Rights): a bill of a branch they cannot open waits with no request, and holds its supplier.

Name another approver before you archive the user who approves: while they have open requests, Odoo refuses to archive them. The requests move to the new person. An archived approver counts as none, and the bills wait. The requests are made when the user is active again.

Only bills posted after the limit is set are judged, and a new limit does not judge old bills again. A bill posted before the module was installed is judged when it is reset to draft and posted again, even with nothing changed. It also waits if code changes its supplier, date or amount while it is posted. A merge of contacts or a new parent company of the supplier does not make it wait. Payments sent before the installation are not checked again, and Odoo can still mark them paid.

A bill can be settled and lack an approval: it was paid while the limit was zero, or it was reset to draft and posted again with its payment still matched. Nothing is held for it. But if its payment is then reset to draft to be corrected, the bill waits, and the payment can be confirmed once the approver has approved the bill. The match between them stays, unless you change the amount of the payment: Odoo then removes it, and you match the two again after the payment is confirmed.

If you uninstall the module, the open requests are deleted, and the ones marked done stay on their bills as activities of the type To-Do.

## What it does not cover

- **A supplier with no waiting bill.** A prepayment, or a payment entered by hand before the bill is posted, is not stopped, and a payment without a bill is not added to the sum. The same goes for a payment entered by hand after the waiting bill was reset to draft or cancelled: a bill that is not posted holds nothing. When the bill is posted and waits, that payment cannot be matched with it until the bill is approved.
- **A payment that names nobody.** Odoo lets a payment be sent with no vendor and no bank account. The module cannot tell whom it pays, so it does not hold it; it only refuses to tie it to a supplier's bill. Out of a bank journal, [Bank Account Guard](../vinsetra_account_bank_guard/README.md) refuses such a payment.
- **An overpayment.** After the approval, a person can pay more than the bill's open amount, and can send the supplier a payment that is not linked to any bill, to another bank account. Only its match with an approved bill that names an account is refused. The amount of a payment is not compared with a small bill that needed no approval either. The form of a payment offers only the supplier's own accounts, but an import or a call over the API can name the account of another contact. Such a payment can be matched with a bill that was approved without a bank account on it, or that needed no approval.
- **Money moved without a payment.** An entry typed by hand that credits a bank account is not a payment, and the hold does not see it. Its match with a waiting bill is refused. With an approved bill, or one that needs no approval, an entry or a bank statement line can be matched, and nobody compares whom it paid: only payments are compared with the bill's supplier and account.
- **A debt typed as a journal entry.** Only vendor bills and purchase receipts are judged and added up.
- **Customer credit notes.** A refund that your company owes to a contact is not judged and not added to the sum, also when the contact is a supplier. Its payment is held only while a bill of that contact waits.
- **Receipts without a supplier.** Each is judged by itself, so several small ones are not added up, and a payment to anybody can be matched with them.
- **Who typed the bill.** Only the person who posted it last, or changed its supplier, date, amount or bank account afterwards, is kept from approving. An approver can approve a bill they entered and somebody else confirmed.
- **The activity.** Marking it done approves the bill as it is at that moment. Use the button on the bill, which compares the supplier, date, amount and bank account with what the page showed. Whoever may write the bill can move the activity's due date.
- **The date of a bill** is typed by the person who enters it, and the bill is judged in the period of that date. If wrong dates put bills 30 days or more apart, they are not added together.
- **Two contacts for one supplier** are two suppliers. Merge duplicates, and keep a supplier's people under its company. The same bank account number entered under another contact is not recognised either: a payment to that contact is not held.
- **Hundreds of open bills of one supplier.** A new parent company of the supplier makes Odoo judge them all again. On a test PC this took 14 seconds for 300 bills, and the time grows faster than their number.
- **Separate companies.** The sum is kept for a company and its branches. Two companies of one database that buy from the same supplier each have a sum and a limit of their own.
- **Credit notes** are not deducted from the sum. A credit note is not checked itself: one that the supplier never sent can settle a waiting bill and so end the hold.
- **Currency rates.** A person with the right "Accounting / Administrator" can change the company's rate, and with it what a bill in another currency counts for.
- **Code that runs with all rights.** Another module can change the supplier of a posted bill in Odoo's superuser mode. The bill then waits for a new approval, and the user it ran for counts as one who changed it.
- **Administrators.** Only an administrator changes the limit and the approver. A user in the group "Access Rights" (developer mode, Settings > Users & Companies > Groups; not the tab of that name on a user's form) can make themselves an administrator, so count them as one.
- **Expenses paid by employees** are booked as purchase receipts of the employee, so they are added up and held in the same way. Employees whose contact has your own company as its parent count as one supplier (the contacts that Odoo makes for employees have no parent): their expenses are added up together, and one that waits holds the payments to all of them. The approver can approve the payment of their own expenses, if somebody else posted them.
- **Bank accounts.** Whether a second person has checked the supplier's account is the question of the other module, [Bank Account Guard](../vinsetra_account_bank_guard/README.md).

Odoo offers "Approve payment" in the list of activity types when somebody schedules an activity on a bill. The module refuses it there: only Odoo itself asks for these approvals.

## How it is built

- The judgment runs on the write of the bill's state, so the Confirm button, a batch, the scheduled posting of future bills and a write over the API are all judged. For a bill the scheduler posts, the person who last changed it or its lines counts as the one who posted it; for a copy of a recurring bill, the person who posted the first one.
- Two bills of one supplier posted at the same moment take turns: PostgreSQL refuses the second, Odoo runs it again, and it is judged with the first one in the sum.
- The hold is a constraint on `account.payment`, and the match is checked when Odoo creates the partial reconciliation. A match is not rewritten, only removed and made again. The entry Odoo makes for the exchange difference of a match is let through, and while a limit is set nobody can add a line to it, change its amounts, or move a line to a bank, cash, credit card or outstanding payments account. While a limit is set, code that settles a bill calls Odoo's own `reconcile()` on the journal items: an `account.partial.reconcile` created directly is refused.
- The activity only shows the approver that a bill waits. The hold reads the bill, so a lost activity would not release it.
- The judgment and the approval cannot be set by hand, over the API or from the context. The same goes for the total, the open amount and the payment status that Odoo computes on bills and credit notes.
- Comments in the code name the places in Odoo's source that each rule rests on. A path such as `account/models/account_move.py` is a file of Odoo, a bare file name is a file of this module.

## Tests

110 tests in `tests/test_payment_approval.py`. The command is in the [README of the repository](../README.md#tests).
