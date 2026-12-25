# Odoo payment controls

[![tests](https://github.com/Vinsetra/odoo-payment-controls/actions/workflows/tests.yml/badge.svg?branch=19.0)](https://github.com/Vinsetra/odoo-payment-controls/actions/workflows/tests.yml?query=branch%3A19.0)

Two modules for Odoo 19 Community that put a second person between a vendor bill and the money.

| Module | Name in Odoo | What it does |
|---|---|---|
| [vinsetra_account_bank_guard](vinsetra_account_bank_guard/README.md) | Bank Account Guard | A payment out of a bank journal goes only to the payee's own trusted bank account, and a person who entered or changed that account cannot trust it. |
| [vinsetra_payment_approval](vinsetra_payment_approval/README.md) | Vendor Payment Approval | A supplier whose bills come to more than a limit in any 30 days is paid only after the approver agrees, and the approver is never the person who posted the bill last or changed its supplier, date, amount or bank account after that. |

Each works alone. Together they ask two different questions about a payment: has a second person trusted this bank account, and, above the limit, has somebody other than the person who posted the bill last agreed to pay it.

The checks on payments do not depend on which button is pressed. They hold for the Pay button, a payment typed by hand, an import, a call over the API and a scheduled job, and they hold for administrators too. A refused step leaves nothing behind, no journal entry included.

One rule does not bind an administrator: an administrator can trust a bank account they entered. On these pages an administrator is a user with the Role "Administrator" (Settings > Users & Companies > Users, the tab Access Rights). The right "Accounting / Administrator", given on the same tab, is another one.

## Install

1. This step needs the person who runs your Odoo 19 Community server. Add the full path of this folder to `addons_path` in the server's configuration file, or copy the module you need into a folder that is already named there, and restart the server. If you copy one module, copy COPYING and COPYING.LESSER with it, and read its README here: it links to this page.
2. Switch on developer mode: Settings > General Settings > Developer Tools > Activate the developer mode. Then open Apps, choose Update Apps List and press Update.
3. Remove the filter Apps from the search box, search for Bank Account Guard or Vendor Payment Approval, and press Activate.
4. Follow the section "Set up" of each module's README. Bank Account Guard works from the moment it is installed; Vendor Payment Approval holds nothing until an administrator sets a limit.

If the database has hundreds of thousands of payments, ask the person who runs the server to install from the command line, with the server's own configuration file and database name: `python odoo-bin -c odoo.conf -d your_database -i vinsetra_account_bank_guard --stop-after-init`. For the other module, or for both, change the name after `-i` (two names with a comma between them); if Odoo was installed from a package, the command is `odoo` instead of `python odoo-bin`. The installation goes through every payment already sent, and the browser may give up before it ends.

Try both on a copy of your database first. Bank Account Guard stops payments to accounts that nobody has trusted yet, so review your suppliers' accounts before you install it in production. It also stops some payments that other apps make themselves, such as company-paid expenses: see [the list](vinsetra_account_bank_guard/README.md#payments-that-other-apps-make). Vendor Payment Approval stops them too while a bill of that vendor waits.

Both modules list what they do not cover. Read those sections before you rely on them: an administrator of the database can always give themselves more rights.

## Tests

193 tests: 83 for Bank Account Guard and 110 for Vendor Payment Approval. The actions under test run as users who have only the rights of their role, except where a test is about code that runs with all rights. The tests do not prove that there is no way round the checks.

GitHub runs the tests after every push and for every pull request, on the official Docker image of Odoo 19.0, build 20261215: each module alone and both together. See [the runs](https://github.com/Vinsetra/odoo-payment-controls/actions/workflows/tests.yml) and [the workflow file](.github/workflows/tests.yml).

To run the tests yourself, clone this repository into the root of an Odoo 19 source checkout, and run from that root, with a PostgreSQL user that may create databases:

    python odoo-bin -d test_payment_controls --addons-path=odoo/addons,addons,odoo-payment-controls -i vinsetra_account_bank_guard,vinsetra_payment_approval --test-tags /vinsetra_account_bank_guard,/vinsetra_payment_approval --stop-after-init

Use a new, empty database: the tests run at the installation. In Git Bash on Windows put `MSYS_NO_PATHCONV=1` before the command, or the tags that start with a slash are turned into paths. The run is complete when the log ends with "0 failed, 0 error(s) of 193 tests"; a smaller number means that a tag was not read. To run one module alone, leave the other out of `-i` and `--test-tags`: the number is then 83 for Bank Account Guard or 110 for Vendor Payment Approval. If a test takes minutes, turn `autovacuum` off on a PostgreSQL server that you use only for tests, as the workflow file does.

The modules were tested on Odoo 19.0 Community, builds 20261127 and 20261215, each alone and both together. They were not tested on Odoo Enterprise or on other versions.

## Report a problem

Open an issue with the steps and the Odoo build. If you found a way round one of the checks, please do not open a public issue: write to hello@vinsetra.com.

## Licence

LGPL-3.0, see [COPYING.LESSER](COPYING.LESSER) and [COPYING](COPYING). Copyright 2026 [Vinsetra](https://vinsetra.com).
