from odoo import api, fields, models


CONTRACT_TERM_CATEGORIES = [
    ('commercial_discount', 'خصم تجاري'),
    ('fees_services', 'رسوم وخدمات'),
    ('advertising_marketing', 'إعلان وتسويق'),
    ('space_rental', 'إيجار مساحات'),
    ('seasonal_discount', 'خصم موسمي'),
    ('penalty', 'غرامة'),
    ('settlement', 'تسوية'),
    ('tax', 'ضريبة'),
]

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
    category = fields.Selection(
        selection=CONTRACT_TERM_CATEGORIES,
        string='التصنيف',
        required=True,
        default='commercial_discount',
        tracking=True,
    )
    calculation_method = fields.Selection(
        selection=CONTRACT_CALCULATION_METHODS,
        string='طريقة الحساب الافتراضية',
        required=True,
        default='both',
        tracking=True,
    )
    application_method = fields.Selection(
        selection=CONTRACT_APPLICATION_METHODS,
        string='طريقة التطبيق',
        required=True,
        default='on_collection',
        tracking=True,
    )
    default_frequency = fields.Selection(
        selection=CONTRACT_FREQUENCIES,
        string='التكرار الافتراضي',
        required=True,
        default='monthly',
        tracking=True,
    )
    is_target_based = fields.Boolean(
        string='مرتبط بتحقيق التارجت',
        default=False,
        help='في الإشعارات الدورية: يصدر الإشعار فقط إذا كانت المبيعات >= التارجت.',
    )
    subject_to_vat_14 = fields.Boolean(
        string='يخضع لضريبة 14%',
        default=False,
        tracking=True,
    )
    vat_tax_id = fields.Many2one(
        comodel_name='account.tax',
        string='ضريبة القيمة المضافة 14%',
        check_company=True,
        domain="[('type_tax_use', 'in', ('sale', 'purchase'))]",
    )
    is_withholding_1 = fields.Boolean(
        string='ضريبة خصم وإضافة 1%',
        default=False,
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

    def _get_effective_vat_tax(self, company):
        """Return the 14% VAT tax configured on the term or on the company."""
        self.ensure_one()
        company = company or self.company_id or self.env.company
        if self.vat_tax_id and (not self.vat_tax_id.company_id or self.vat_tax_id.company_id == company):
            return self.vat_tax_id
        if company.contract_vat_tax_id:
            return company.contract_vat_tax_id
        return self.env['account.tax'].search([
            *self.env['account.tax']._check_company_domain(company),
            ('type_tax_use', '=', 'sale'),
            ('amount_type', '=', 'percent'),
            ('amount', '=', 14.0),
        ], limit=1)

