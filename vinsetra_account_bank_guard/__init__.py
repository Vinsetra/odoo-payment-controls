from odoo.tools import split_every

from . import models
from .models.res_partner_bank import LEFT


def post_init_hook(env):
    """What was there before the module, written by SQL: a write of these fields would note a change on every contact, and
    make the installer the last person who wrote each account and payment.

    Accounts: Odoo knows who created and who last wrote each one, so they count as the people who entered it (create_uid)
    and, while it is untrusted, as those who changed it (write_uid too). The administrator's and the superuser's writes are
    kept: a person from the list still cannot trust what they typed.

    Payments that already left draft: the recipient each one names is recorded as it stands. The guard judges a payment when
    it leaves draft, and without the record it would judge these when Odoo marks them paid, and refuse the match of an old
    payment that names no account or an untrusted one.
    """
    env.flush_all()
    env.cr.execute("""
        WITH entered AS (
            UPDATE res_partner_bank SET vinsetra_entered_by_id = create_uid WHERE vinsetra_entered_by_id IS NULL
            RETURNING id, create_uid, write_uid, allow_out_payment
        )
        INSERT INTO vinsetra_bank_guard_editor_rel (bank_id, user_id)
        SELECT entered.id, people.user_id
          FROM entered CROSS JOIN LATERAL (VALUES (entered.create_uid), (entered.write_uid)) AS people (user_id)
         WHERE entered.allow_out_payment IS NOT TRUE AND people.user_id IS NOT NULL
            ON CONFLICT DO NOTHING
    """)
    env.invalidate_all()
    Payment = env["account.payment"].sudo()
    for ids in split_every(1000, Payment.search(LEFT).ids):
        keys = [(payment_id, key) for payment_id, key in Payment.browse(ids)._vinsetra_keys().items() if key]
        env.cr.execute(
            "UPDATE account_payment SET vinsetra_sent_to = sent.key "
            "FROM unnest(%s::int[], %s::text[]) AS sent (id, key) WHERE account_payment.id = sent.id",
            [[payment_id for payment_id, _key in keys], [key for _payment_id, key in keys]])
        env.invalidate_all()
