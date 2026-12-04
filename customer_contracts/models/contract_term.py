from odoo import api, fields, models


CONTRACT_CALCULATION_BASIS = [
    ('collected_amount', 'المبلغ المحصل'),
    ('net_sales', 'صافي المبيعات (الفواتير - المرتجعات)'),
    ('gross_sales', 'إجمالي المبيعات (الفواتير)'),
    ('invoice_line', 'قيمة سطر الفاتورة'),
]

CONTRACT_CALCULATION_METHODS = [
    ('percentage', 'نسبة %'),
    ('fixed', 'قيمة ثابتة'),
    ('both', 'نسبة أو قيمة'),
]

CONTRACT_APPLICATION_METHODS = [
    ('on_invoice_line', 'على سطور الفاتورة'),
    ('periodic_credit_note', 'إشعار دائن دوري'),
    ('on_collection', 'عند التحصيل'),
    ('on_occurrence', 'عند الحدوث'),
    ('withholding_tax', 'ضريبة خصم وإضافة (1%)'),
]

CONTRACT_FREQUENCIES = [
    ('once', 'مرة واحدة'),
    ('monthly', 'شهري'),
    ('quarterly', 'ربع سنوي'),
    ('semi_annual', 'نصف سنوي'),
    ('yearly', 'سنوي'),
]


class CustomerContractTermCategory(models.Model):
    _name = 'customer.contract.term.category'
    _description = 'تصنيف بنود العقود (Term Category)'
    _order = 'sequence, id'

    sequence = fields.Integer(string='الترتيب', default=10)
    code = fields.Char(string='الكود', copy=False, index='btree_not_null')
    name = fields.Char(string='اسم التصنيف', required=True, translate=True)
    active = fields.Boolean(string='نشط', default=True)
    description = fields.Text(string='ملاحظات')

    _code_unique = models.Constraint(
        "UNIQUE (code)",
        "كود تصنيف البند يجب أن يكون فريداً.",
    )


class CustomerContractTerm(models.Model):
    _name = 'customer.contract.term'
    _description = 'بند العقد الأساسي (Master Term)'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'analytic.mixin']
    _order = 'sequence, id'
    _check_company_auto = True

    sequence = fields.Integer(string='الترتيب', default=10)
    code = fields.Char(string='الكود', copy=False, index='btree_not_null')
    name = fields.Char(string='اسم البند', required=True, translate=True, tracking=True)
    active = fields.Boolean(string='نشط', default=True, tracking=True)
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='الشركة',
        default=lambda self: self.env.company,
        index=True,
    )
    calculation_basis = fields.Selection(
        selection=CONTRACT_CALCULATION_BASIS,
        string='أساس الحساب',
        required=True,
        default='collected_amount',
        tracking=True,
    )
    @api.model
    def _default_category_id(self):
        cat = self.env.ref(
            'customer_contracts.contract_term_category_commercial_discount',
            raise_if_not_found=False,
        )
        return cat or self.env['customer.contract.term.category'].search([], limit=1)

    category_id = fields.Many2one(
        comodel_name='customer.contract.term.category',
        string='التصنيف',
        required=True,
        default=_default_category_id,
        ondelete='restrict',
        tracking=True,
    )
    calculation_method = fields.Selection(
        selection=CONTRACT_CALCULATION_METHODS,
        string='طريقة الحساب الافتراضية',
        required=True,
        default='both',
        tracking=True,
    )
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='الحساب المحاسبي',
        check_company=True,
        domain="[('account_type', '!=', 'off_balance')]",
        tracking=True,
    )
    notes = fields.Text(string='ملاحظات')

    @api.depends('code', 'name')
    def _compute_display_name(self):
        for term in self:
            if term.code:
                term.display_name = f"[{term.code}] {term.name}"
            else:
                term.display_name = term.name or ''

