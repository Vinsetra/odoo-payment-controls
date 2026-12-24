"""Until this version a bill settled only by a draft counted as paid. Now it waits for its approval, so its approver is asked.

At the end of the upgrade, when every module is loaded: whether the approver may read a bill is asked too, and a record rule of
another module may name a field of that module."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    companies = env["res.company"].search([("parent_id", "=", False), ("vinsetra_approval_limit", ">", 0.0)])
    companies._vinsetra_approval_sync_open_bills()
