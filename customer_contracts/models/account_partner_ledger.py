# -*- coding: utf-8 -*-
from odoo import api, models
from odoo.tools import SQL


class AccountPartnerLedgerReportHandler(models.AbstractModel):
    _inherit = 'account.partner.ledger.report.handler'

    @api.model
    def _get_subformulas_rules(self):
        rules = super()._get_subformulas_rules()
        rules.update({
            'sub_partner_name': {
                'to_sql': lambda query: SQL(
                    "(SELECT rp.name FROM account_move am "
                    "JOIN res_partner rp ON rp.id = am.partner_id "
                    "WHERE am.id = %s)",
                    query.table.move_id,
                ),
            },
            'customer_branch_name': {
                'to_sql': lambda query: SQL(
                    "(SELECT cb.name FROM account_move am "
                    "JOIN customer_branch cb ON cb.id = am.customer_branch_id "
                    "WHERE am.id = %s)",
                    query.table.move_id,
                ),
            },
        })
        return rules
