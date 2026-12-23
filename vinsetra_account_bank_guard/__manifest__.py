{
    "name": "Bank Account Guard",
    "summary": "A payment out of a bank journal goes only to the payee's own trusted account, and a person who entered or "
               "changed that account cannot trust it",
    # Odoo would otherwise read README.md as reStructuredText (odoo/modules/module.py).
    "description": "A payment that takes money out of a bank journal is refused unless its recipient account belongs to the "
                   "payee and is trusted, for every user. Odoo records everybody who entered or changed a bank account "
                   "since it was last trusted, and none of them can trust it: another person must (administrators of the "
                   "database are not bound by this). Purchase administrators, and the group 'Supplier records' for a buyer "
                   "who must not approve purchase orders of any amount, enter and change the bank accounts of outside "
                   "contacts, and cannot trust them; the group can also maintain contacts and vendor prices. What it does, "
                   "what it does not cover, and why: https://github.com/Vinsetra/odoo-payment-controls",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "license": "LGPL-3",
    "author": "Vinsetra",
    "website": "https://github.com/Vinsetra/odoo-payment-controls",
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
