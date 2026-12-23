{
    "name": "Vendor Payment Approval",
    "summary": "A supplier whose bills come to more than a limit in any 30 days is paid only after the approver agrees, "
               "and nobody approves a bill they posted or changed after it was posted",
    # Odoo would otherwise read README.md as reStructuredText (odoo/modules/module.py).
    "description": "When a vendor bill is posted, Odoo adds up the supplier's posted bills in every 30-day period around "
                   "its date; above the company's limit the bill waits for the company's approver, who gets an activity "
                   "on it. While one bill of a supplier waits, no payment to that supplier leaves draft, by any route, and "
                   "nothing is matched with the waiting bill but a credit note. A draft bill is not paid while a "
                   "limit is set. Nobody approves a bill they posted or changed after it was posted. What it does, "
                   "what it does not cover, and why: https://github.com/Vinsetra/odoo-payment-controls",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "license": "LGPL-3",
    "author": "Vinsetra",
    "website": "https://github.com/Vinsetra/odoo-payment-controls",
    "depends": ["account"],
    "data": [
        "data/mail_activity_type.xml",
        "views/account_move_views.xml",
        "views/res_config_settings_views.xml",
    ],
    "post_init_hook": "post_init_hook",
    "uninstall_hook": "uninstall_hook",
    "installable": True,
}
