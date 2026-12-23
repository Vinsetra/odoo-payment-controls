from odoo.tools import split_every

from . import models
from .models.common import APPROVE_TYPE, LEFT, stamping


def post_init_hook(env):
    """Payments sent before the module was installed count as let go to the payee and bank account they name. The hold judges
    a payment when it leaves draft; without the record it would judge these when Odoo marks them paid, and refuse the match
    of an old payment while a new bill of the same supplier waits. Written by SQL: a write would make the installer the last
    person who wrote each payment."""
    env.flush_all()
    Payment = env["account.payment"].sudo()
    for ids in split_every(1000, Payment.search(LEFT).ids):
        keys = [(payment.id, payment._vinsetra_approval_released_key()) for payment in Payment.browse(ids)]
        keys = [(payment_id, key) for payment_id, key in keys if key]
        env.cr.execute(
            "UPDATE account_payment SET vinsetra_released_to = sent.key "
            "FROM unnest(%s::int[], %s::text[]) AS sent (id, key) WHERE account_payment.id = sent.id",
            [[payment_id for payment_id, _key in keys], [key for _payment_id, key in keys]])
        env.invalidate_all()


def uninstall_hook(env):
    """Odoo removes the module's activity type with the module, and refuses while an activity has it (mail/models/
    mail_activity.py, `activity_type_id`, `ondelete`). The open requests go with the module. Those marked done are the history
    of the bills and stay, as activities of the type To-Do; Odoo moves only the open ones itself (mail/models/
    mail_activity_type.py, `unlink`)."""
    kind = env.ref(APPROVE_TYPE, raise_if_not_found=False)
    if not kind:
        return
    requests = stamping(env["mail.activity"].sudo().with_context(active_test=False)).search([
        ("activity_type_id", "=", kind.id)])
    waiting = requests.filtered("active")
    todo = env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
    (requests - waiting).write({"activity_type_id": todo.id if todo else False})
    waiting.unlink()
