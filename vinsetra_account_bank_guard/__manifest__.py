{
    "name": "Bank Account Guard",
    "summary": "A new or changed vendor bank account must be trusted by a second person before a payment from a bank "
               "journal goes to it",
    # Odoo would otherwise read README.md as reStructuredText (odoo/modules/module.py).
    "description": "A payment that takes money out of a bank journal is refused unless its recipient account belongs to the "
                   "payee and is trusted, for every user; only a payment to another company of the same database may name no "
                   "account. From the installation on, Odoo records everybody who entered or changed the bank account of a "
                   "vendor since it was last trusted, and none of them can trust it: another person must (administrators of "
                   "the database are not bound by this). Purchase administrators, and the group 'Supplier records', for a "
                   "buyer who should not get their right to approve purchase orders of any amount, enter and change the bank "
                   "accounts of outside contacts; this alone does not let them trust an account. The group can also maintain "
                   "contacts and vendor prices. README.md in the module folder says what it does, what it does not cover, and why.",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "license": "LGPL-3",
    "author": "Vinsetra",
    "website": "https://github.com/Vinsetra/odoo-payment-controls",
    "support": "hello@vinsetra.com",
    "images": ["static/description/main_screenshot.png"],
    "depends": ["account", "purchase"],
    "data": [
        "security/vinsetra_account_bank_guard_groups.xml",
        "security/ir.model.access.csv",
        "views/purchase_menus.xml",
        "views/res_partner_bank_views.xml",
    ],
    "post_init_hook": "post_init_hook",
    "installable": True,
}
