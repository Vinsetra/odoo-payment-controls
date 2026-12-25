# Bank Account Guard

A payment out of a bank journal goes only to the payee's own trusted bank account, and a person who entered or changed that account cannot trust it.

The case it was written for: a letter "from the supplier" says that their bank details have changed. Somebody types the new account in, and the next payment can go to it. With this module that takes two people: the one who typed the account cannot be the one who trusts it, and no payment to it leaves draft before it is trusted.

Odoo 19 Community. Depends on `account` and `purchase`, so the Purchase app is installed too if you do not have it. Licence LGPL-3.

## What Odoo Community does without it

- A bank account has a "Send Money" switch, trusted or untrusted, but a payment is posted to an untrusted account all the same.
- A person who may change bank accounts and has the right "Bank / Validate bank account" can trust any account, the one they have just typed in included.
- A trusted account keeps its number and its contact (Account Holder on the form) locked. The holder name (Account Holder Name), the bank and the clearing number stay open to change.
- A buyer cannot enter a supplier's bank account at all without the right "Contact / Creation", which opens every contact and its bank accounts. Only the accounts of employees stay closed, if you use the Employees app and the buyer has no right in it or in Invoicing.

## What it adds

**The payment check.** A payment that leaves draft and takes money out of a bank journal is refused unless its recipient bank account is set, belongs to the payee itself and is trusted. An archived account counts as none. For a bill or a customer refund of a person who works for a company, Odoo pays the company, so the account must be on the company's own contact. This holds for every user, administrators and scheduled jobs included, and for customer refunds. Cash and credit card payments and money coming in are left alone. A payment to another company of the same database may name no account.

A payment that names no payee is refused too. When you move money from the bank to your own cash box or card, choose your own company as the payee: Odoo then fills in the company's own account. The company needs a trusted one first: the person who checks accounts ([Set up](#set-up), step 3) enters it in Invoicing > Vendors > Vendor Bank Accounts, with your company as the Account Holder and "Send Money" on.

If the journal entry of a payment that comes in also has a line that takes money out of the bank account (100 in, 2 out), it needs a trusted account of the payer. A fee written off in Register Payment is left alone.

A payment that was sent is judged again when its payee, account, amount or currency changes, also when the currency changes because another journal was chosen. A payment whose journal entry is posted counts as sent. Switching the trust of its account off later does not stop it: reset the payment to draft, and it is checked again when it is posted.

**Two people for an account.** Each bank account shows "Entered by", the person who entered it or last changed where the money goes, and "Changed since trusted by". Earlier people are in the history of the account. Whoever entered the account, or changed its number, holder, bank or clearing number since it was last trusted, cannot trust it. Trusting it empties the list. Whoever has the right to trust accounts may still switch the trust off, for their own entries too. An account that was deleted and entered again is untrusted, unless it belongs to one of your own companies. A new name of the contact also changes the holder name of its untrusted accounts, so it counts as a change by the person who typed the name; a trusted account keeps the old holder name, unless it belongs to one of your own companies.

**A trusted account is locked.** Its holder name, bank and clearing number are locked together with the number, until a person with the right to trust accounts switches the trust off. The payment codes that some country packages of Odoo add, and print in a QR code or a payment file in place of the number, are locked too. The one left out is the merchant code of Indonesia's QRIS, which only an administrator can see or change.

**A payment keeps the account it names.** While a payment is in process or paid, the details the bank uses (number, holder, bank, clearing number) cannot be changed on its account, even after the trust is switched off. New details are entered as a new bank account.

Both locks have one exception: when you rename one of your own companies, its accounts take the new holder name.

If only the holder, the bank or the clearing number was wrong and the number stays the same: switch "Send Money" off on the old account, choose another contact in Account Holder, for example one you make for old accounts, and enter the number again for the supplier. Odoo keeps one account of a number per contact, so the old one has to move first; it keeps its old holder name. Another person trusts the new account.

**The merge of contacts is checked.** An account that a merge moves to another contact loses its trust. If a merge would switch a sent payment to a different account record that is not trusted, the merge is refused. Only an administrator merges the contact of one of your own companies with another contact.

**A journal keeps its kind.** There are three kinds: bank; cash and credit card, which may change into each other; and all others. A journal with entries or payments keeps its kind, so a payment cannot be sent from a "cash" journal that is then turned into a bank.

Only a person with the right "Accounting / Administrator", or an administrator of the database, names, changes or removes the Outstanding Payments or Outstanding Receipts account of a payment method in a journal. A payment is booked on that account, and by it the check knows whether the money left the bank or the cash box.

**Buyers maintain the supplier records.** Purchase administrators, and the new group "Supplier records", enter and change the bank accounts of outside contacts. This alone does not let them trust an account: that takes the right "Bank / Validate bank account". They find the list in Purchase > Orders > Vendor Bank Accounts, so a buyer needs no right in Invoicing for it. The list shows the accounts of all contacts, your own companies included; those of employees are in it only for a person who also has Accounting / Invoicing or a right in the Employees app. A buyer can change only those of outside contacts.

An outside contact is not a company of the database, and neither it nor any person under it is an employee or a user, portal users included. If somebody at a supplier uses your portal, a person with "Contact / Creation" enters that supplier's accounts.

The group is for a buyer who should not be a Purchase administrator, because that right approves purchase orders of any amount. It can also maintain contacts and vendor prices.

Without "Contact / Creation", neither the group nor a Purchase administrator can move a contact to another company, or change whether it is a company, unless it is an outside contact.

## Set up

1. Before you install it, check the bank accounts of your suppliers and switch "Send Money" on for those that are right. After the installation this takes a person who did not enter the account. The accounts are on the page Invoicing of the supplier's contact, which people with a right in Invoicing can see. If the contact is a person who works for a company, open the contact of the company. If the Contacts app is installed, an administrator also has the whole list in Contacts > Configuration > Bank Accounts > Bank Accounts. Everybody else you pay from the bank needs a trusted account too: employees whose expenses you pay back, customers who get a refund, and your own company when you move money to the cash box or a card.
2. Install the module. For the accounts that are already there, "Entered by" is the user who created the account. An untrusted one also lists the user who last changed it. One that is already trusted stays trusted, whoever entered it, so switch "Send Money" off for those you have not checked. Nobody is recorded as having changed such an account, so the person who entered it can switch it on again alone: look at "Entered by" and the history first.
3. Choose the person who checks new accounts, for example by calling the supplier on the number you already have, and give them three rights in Settings > Users & Companies > Users, the tab Access Rights: "Bank / Validate bank account", which lets them trust an account; "Contact / Creation", without which Odoo does not let them change one; and Accounting / Invoicing, which shows them the list. For somebody who should have no Invoicing right and check outside contacts only, Purchase / User and the group "Supplier records" (step 4) do in place of the last two.
4. Give the group "Supplier records" to buyers who enter suppliers, beside their usual Purchase / User right: in [developer mode](../README.md#install), Settings > Users & Companies > Groups. Take "Contact / Creation" away from the buyers who should enter the accounts of outside contacts only.

At least two people are needed: one enters accounts, another has the rights to trust them. If the person who trusts accounts corrects one, somebody else with those rights must trust it.

The person who checks accounts finds them, with their holders, in Invoicing > Vendors > Vendor Bank Accounts, or in Purchase > Orders > Vendor Bank Accounts. The accounts of employees are in both lists only for a person with Accounting / Invoicing or a right in the Employees app. To check many at once, use the filter Untrusted, tick the rows that are right, and switch "Send Money" on in one of them. The people named in "Changed since trusted by" cannot do this for their own.

Before you trust an account, reload its page, and read the number once more after the save. Somebody else may have changed the account while the page was open, and the trust is given to the number in the database.

If the supplier no longer uses the old account, switch its "Send Money" off and archive it. Otherwise Odoo can keep putting the old account on new bills, and a payment to it is not refused.

Accounts that come in by an import or with an electronic invoice are untrusted, unless an administrator imports them with "Send Money" switched on.

Payments sent before the installation are not checked, and Odoo can still mark them paid. One whose payee, account, amount or currency changes, or that is reset to draft and posted again, is checked like a new one.

## What it does not cover

- **Administrators.** An administrator can trust an account they entered, because they can give themselves any right. A user in the group "Access Rights" (developer mode, Settings > Users & Companies > Groups; not the tab of that name on a user's form) can make themselves an administrator, so count them as one. The payment check holds them all.
- **Accounts of your own companies.** Only Odoo's own right governs who trusts them, so that a new bank journal works at once. A person with that right can enter such an account and pay to it.
- **Money moved without a payment.** An entry typed by hand in a bank journal and a bank statement line are not payments, so the check does not see them. A statement line records money that has already moved.
- **A payment recorded in the wrong journal.** Cash journals are not checked, and somebody can record a bank transfer as a cash payment. In a new Community database the entries do not show the difference: payments of the bank and of the cash box are all booked on one account, Outstanding Payments. A person with the right "Accounting / Administrator" can give each journal an account of its own: Invoicing > Configuration > Accounting > Journals, the page Outgoing Payments, the column Outstanding Payments accounts. Odoo shows that column only to a user in the group "Show Accounting Features - Readonly" (developer mode, Settings > Users & Companies > Groups).
- **Journals set up by a person with the right "Accounting / Administrator".** A cash journal that uses the bank's own account, for example.
- **Accounts from an electronic invoice.** When Odoo receives the invoice by itself, by e-mail for example, nobody counts as the person who entered the account, so one person with the rights to trust it is enough: compare it with what you already know about the supplier. When a person uploads the invoice, that person counts as the one who entered the account.
- **Payment codes of other add-ons.** If another module adds a payment code of its own to the bank account, a developer has to name it: see "How it is built".
- **The bank's own name and BIC.** They belong to the bank record, and a change there shows on every account at that bank. Only "Contact / Creation" may write it.
- **A bill and a larger credit note paid in one step.** If the credit note names your company's own bank account, and both are selected and registered as separate payments, Odoo itself puts your own account on the payment of the bill, and the check refuses it. Pay the bill on its own.
- **What happens at the bank.** A payment in Odoo Community sends nothing to the bank by itself. Somebody still types or signs the transfer, and should compare it with the payment.

## Payments that other apps make

Some apps make a payment and post it in one step, or do not show the bank account on it, so there is no place to choose one: Odoo takes the one named on the bill or, if there is none, the first one in the payee's list. From a bank journal the check refuses these payments too, when that account is not trusted, when the payee has none, or when the payment names no payee:

- an expense paid by the company (Expenses);
- a refund of an online payment;
- a check, whose form does not show the bank account;
- the closing of a Point of Sale session, in two cases: the day's refunds on a bank payment method are more than its sales; or the method has "Identify Customer" on, and a customer got a refund.

On an expense, name the payee in the field Vendor. If Odoo takes an old account, archive it, or put the trusted one first: on the contact's page Invoicing point at the line under Bank accounts, press the arrow that appears, and drag the trusted account to the top of the list that opens. In the first of the two cases of Point of Sale the payment names no payee, and there is no field for one.

If you use one of them, try it on a copy of your database first. Expenses paid by a company card can go through a credit card journal, which is not checked.

## How it is built

- Odoo has a refusal of its own for untrusted accounts, for the payment methods named in `_get_method_codes_needing_bank_account` (`account/models/account_payment.py`). In Community that list is empty.
- The payment check is a constraint on `account.payment`, so it runs on every write of the state, not only in `action_post`. A payment records the recipient it was let through with, and is judged again only when the recipient, the journal, the type, the amount or the entry gives a reason.
- Money out is read from the journal entry as well as from the payment type, because a payment can be created with lines of its own.
- A payment that is sent while somebody changes its account in another session is refused by PostgreSQL and run again by Odoo, so it is judged on the account as it is after the change.
- The marks the module puts in the context are Python objects. A context sent over the API is JSON and cannot hold them, so a caller cannot switch a check off.
- A module that adds its own field with a payment address to `res.partner.bank` adds that field to `_vinsetra_routing_fields`. It is then locked and recorded like the number.
- Comments in the code name the places in Odoo's source that each rule rests on. A path such as `account/models/account_payment.py` is a file of Odoo, a bare file name is a file of this module.

## Tests

83 tests in `tests/test_bank_guard.py`. The command is in the [README of the repository](../README.md#tests).
