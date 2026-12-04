from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    contract_vat_tax_id = fields.Many2one(
        comodel_name='account.tax',
        string='ضريبة القيمة المضافة لبنود العقود (14%)',
        domain="[('type_tax_use', 'in', ('sale', 'purchase'))]",
    )
    contract_wht_account_id = fields.Many2one(
        comodel_name='account.account',
        string='حساب ضريبة الخصم والإضافة (1%)',
        domain="[('account_type', '!=', 'off_balance')]",
    )


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    contract_vat_tax_id = fields.Many2one(
        related='company_id.contract_vat_tax_id',
        readonly=False,
    )
    contract_wht_account_id = fields.Many2one(
        related='company_id.contract_wht_account_id',
        readonly=False,
    )

