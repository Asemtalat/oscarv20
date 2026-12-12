from odoo import api, fields, models


class CustomerBranch(models.Model):
    _name = 'customer.branch'
    _description = 'الفروع والمنافذ (Customer Branches / Outlets)'
    _order = 'name, id'

    name = fields.Char(string='اسم الفرع / المنفذ', required=True, index=True)
    code = fields.Char(string='الكود', copy=False, index='btree_not_null')
    active = fields.Boolean(string='نشط', default=True)
    address = fields.Char(string='العنوان')
    phone = fields.Char(string='الهاتف')
    notes = fields.Text(string='ملاحظات')
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='الشركة',
        default=lambda self: self.env.company,
        index=True,
    )
    partner_ids = fields.Many2many(
        comodel_name='res.partner',
        relation='res_partner_customer_branch_rel',
        column1='branch_id',
        column2='partner_id',
        string='العملاء',
    )

    @api.depends('code', 'name')
    def _compute_display_name(self):
        for branch in self:
            if branch.code:
                branch.display_name = f"[{branch.code}] {branch.name}"
            else:
                branch.display_name = branch.name or ''
