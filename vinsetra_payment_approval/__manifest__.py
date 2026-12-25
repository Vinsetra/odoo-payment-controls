{
    "name": "Vendor Payment Approval",
    "summary": "Adds up each supplier's bills in any 30 days. Above your limit, the payment waits for the approver, even "
               "when one large bill was split into several small ones",
    # Odoo would otherwise read README.md as reStructuredText (odoo/modules/module.py).
    "description": "When a vendor bill or a purchase receipt is posted, Odoo adds up the supplier's posted bills and "
                   "receipts in every 30-day period that contains its date; above the company's limit the bill waits for the "
                   "company's approver, who gets an activity on it. While one bill of a supplier waits, nobody in the "
                   "company, an administrator included, can confirm a payment that names that supplier, and only a credit "
                   "note can be matched with the waiting bill. A draft bill is not paid while a limit is set. The person who posted the bill last, and anybody who has changed its supplier, "
                   "date, amount or bank account since then, cannot approve it. README.md in the module folder says what it "
                   "does, what it does not cover, and why.",
    "version": "19.0.1.1.0",
    "category": "Accounting/Accounting",
    "license": "LGPL-3",
    "author": "Vinsetra",
    "website": "https://github.com/Vinsetra/odoo-payment-controls",
    "support": "hello@vinsetra.com",
    "images": ["static/description/main_screenshot.png"],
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
