from odoo import fields, models


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد',
        copy=False,
        index='btree_not_null',
    )

