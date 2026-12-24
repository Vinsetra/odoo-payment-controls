"""What the parts of the module share."""

from odoo.addons.base.models.ir_model import MODULE_UNINSTALL_FLAG
from odoo.tools import float_repr

MODULE = "vinsetra_payment_approval"
# The documents judged when they are posted: vendor bills and purchase receipts. Credit notes lower nothing.
JUDGED_TYPES = ("in_invoice", "in_receipt")
CREDIT_NOTE = "in_refund"
# The period: a bill's date and the 29 days before it, and every other period of that length that holds the bill.
DAYS = 30
# A bill still to be paid: Odoo's own block of a payment (`action_toggle_block_payment`) keeps it waiting too.
UNPAID = ("not_paid", "partial", "blocked")
# A bill whose amount is still open in its own lines, whatever its payment status. Odoo marks a bill paid when a payment with no
# journal entry is linked to it (account/models/account_move.py, `_compute_payment_state`, `matched_payment_ids`), and no line
# of the bill is matched then.
OPEN = ["|", ("payment_state", "in", UNPAID), ("amount_residual", "!=", 0.0)]
# A bill matched with an entry that is not posted. Odoo lets a draft be matched, keeps the matches of an entry reset to draft
# (account/models/account_move.py, `button_draft`), and calls the bill paid all the same. The state is read from the entry,
# not from the copy of it on the lines (`parent_state`).
PAID_BY_A_DRAFT = [
    ("line_ids", "any", [("matched_debit_ids", "any", [("debit_move_id.move_id.state", "!=", "posted")])])]
# The states of a payment that left draft (account/models/account_payment.py, `state`).
SENT = ("in_process", "paid")
# The payments whose money left by the books: sent, or in another state with their journal entry posted all the same.
LEFT = ["|", ("state", "in", SENT), ("move_id.state", "=", "posted")]
# The accounts money moves through: a bank, cash or credit card account (account.account, `account_type`), and the
# outstanding accounts: those the payment methods name (account.payment.method.line, `payment_account_id`), and the company's
# own, on which Odoo books a payment whose method names none (account/models/account_payment.py, `_get_outstanding_account`).
MONEY_TYPES = ("asset_cash", "liability_credit_card")
# The approval requests: an activity of this type on the bill, assigned to the approver.
APPROVE_TYPE = MODULE + ".mail_activity_type_approve_payment"
# Our context keys. Each value is an object of this module, which a caller's context, sent as JSON, cannot hold:
# - while the module writes its own fields and requests;
STAMP_KEY = MODULE + "_stamp"
STAMPING = object()
# - while Odoo matches entries itself, with the amounts it reads from them, and while it makes the exchange difference entry
#   of such a match (account_move_line.py);
RECONCILE_KEY = MODULE + "_reconcile"
RECONCILING = object()
EXCHANGE_KEY = MODULE + "_exchange"
EXCHANGING = object()
# - while Odoo computes the amounts of a document (account_move.py, `_compute_amount`);
COMPUTE_KEY = MODULE + "_compute"
COMPUTING = object()
# - the documents an outer write already compares before and after (account_move.py, `_vinsetra_approval_watch`);
WATCHED_KEY = MODULE + "_watched"
# - the people behind the bills the superuser posts, taken before Odoo's posting writes them (account_move.py, `_post`);
POSTERS_KEY = MODULE + "_posters"
# - the payments an outer create checks together at its end (account_payment.py, `create`).
DEFERRED_KEY = MODULE + "_deferred"


class Posters(dict):
    """Bill id: the user who stands for its posting."""


class Watched(frozenset):
    """The ids of the documents an outer write watches."""


class Deferred(set):
    """The ids of the payments an outer create checks at its end. After that end it is closed: the context lives on in what
    Odoo runs later, as the messages on tracked fields at the end of the call."""
    closed = False


def stamped(env):
    return env.context.get(STAMP_KEY) is STAMPING


def stamping(records):
    """The records in a context that lets the module write its own fields. Odoo marks a bill written outside its own
    posting as changed by hand (account/models/account_move.py, `write`, `is_manually_modified`); the module's writes are not."""
    return records.with_context(**{STAMP_KEY: STAMPING, "skip_is_manually_modified": True})


def key_amount(amount, currency):
    """An amount of a stored key. The zeros at its end are left out, so that it stays the same text when an administrator
    gives the currency more decimal places (Odoo refuses fewer, account/models/res_currency.py, `write`)."""
    text = float_repr(amount, currency.decimal_places)
    return text.rstrip("0").rstrip(".") if "." in text else text


def reconciling(env):
    return env.context.get(RECONCILE_KEY) is RECONCILING


def exchanging(env):
    return env.context.get(EXCHANGE_KEY) is EXCHANGING


def computing(env):
    return env.context.get(COMPUTE_KEY) is COMPUTING


def uninstalling(env):
    """Odoo is removing this module: Odoo's key for it is in the context (base/models/ir_model.py, MODULE_UNINSTALL_FLAG), and
    the module has the state "to remove", which only an administrator's uninstall sets (base/models/ir_module.py,
    `button_uninstall`) and which lasts until `module_uninstall` ends."""
    if not env.context.get(MODULE_UNINSTALL_FLAG):
        return False
    module = env["ir.module.module"].sudo().search([("name", "=", MODULE)], limit=1)
    return module.state == "to remove"


def money_lines(lines):
    """The lines on an account money moves through (MONEY_TYPES and the outstanding accounts)."""
    lines = lines.sudo()
    outstanding = lines.env["account.payment.method.line"].search(
        [("payment_account_id", "in", lines.account_id.ids)]).payment_account_id
    for company in lines.company_id:
        template = lines.env["account.chart.template"].with_context(allowed_company_ids=company.root_id.ids)
        for name in ("account_journal_payment_debit_account_id", "account_journal_payment_credit_account_id"):
            outstanding |= template.ref(name, raise_if_not_found=False) or company.transfer_account_id
    return lines.filtered(lambda line: line.account_id.account_type in MONEY_TYPES or line.account_id in outstanding)
