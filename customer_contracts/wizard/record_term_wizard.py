from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from ..models.contract_term import CONTRACT_APPLICATION_METHODS


class CustomerContractRecordTermWizard(models.TransientModel):
    _name = 'customer.contract.record.term.wizard'
    _description = 'تسجيل بند على العقد (Record Term Wizard)'
    _inherit = ['analytic.mixin']
    _check_company_auto = True

    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد',
        required=True,
        readonly=True,
    )
    company_id = fields.Many2one(related='contract_id.company_id', readonly=True)
    currency_id = fields.Many2one(related='contract_id.currency_id', readonly=True)
    partner_id = fields.Many2one(related='contract_id.partner_id', readonly=True)

    term_id = fields.Many2one(
        comodel_name='customer.contract.term',
        string='البند',
        required=True,
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]",
    )
    application_method = fields.Selection(
        selection=CONTRACT_APPLICATION_METHODS,
        string='طريقة التطبيق',
        required=True,
        default='on_occurrence',
    )
    value_type = fields.Selection(
        selection=[
            ('percentage', 'نسبة'),
            ('fixed', 'قيمة'),
        ],
        string='نوع القيمة',
        required=True,
        default='fixed',
    )
    rate = fields.Float(string='النسبة %', digits='Discount', default=0.0)
    fixed_amount = fields.Monetary(string='القيمة الثابتة', currency_field='currency_id', default=0.0)
    base_amount = fields.Monetary(
        string='الأساس (قيمة العملية)',
        currency_field='currency_id',
        default=0.0,
        help='يستخدم لحساب مبلغ الإشعار الدائن إذا كانت طريقة الحساب نسبة.',
    )
    computed_amount = fields.Monetary(
        string='القيمة المحسوبة للإشعار',
        currency_field='currency_id',
        compute='_compute_computed_amount',
        store=True,
        readonly=False,
    )
    date = fields.Date(
        string='التاريخ',
        required=True,
        default=fields.Date.context_today,
    )
    date_to = fields.Date(
        string='إلى تاريخ',
        help='اختياري؛ في حال تركه فارغاً يتم استخدام نفس التاريخ.',
    )
    reference = fields.Char(string='المرجع (رقم الأوردر / العملية)')
    notes = fields.Char(string='ملاحظات')
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='الحساب المحاسبي',
        check_company=True,
        domain="[('account_type', '!=', 'off_balance')]",
    )
    subject_to_vat_14 = fields.Boolean(string='يخضع لضريبة 14%')
    create_credit_note = fields.Boolean(
        string='إنشاء إشعار دائن مسودة',
        default=True,
    )

    @api.depends('value_type', 'rate', 'fixed_amount', 'base_amount', 'currency_id')
    def _compute_computed_amount(self):
        for wizard in self:
            if wizard.value_type == 'fixed':
                amt = wizard.fixed_amount
            else:
                amt = wizard.base_amount * (wizard.rate / 100.0)
            wizard.computed_amount = wizard.currency_id.round(amt) if wizard.currency_id else amt

    @api.onchange('term_id')
    def _onchange_term_id(self):
        for wizard in self:
            if not wizard.term_id:
                continue
            term = wizard.term_id
            wizard.application_method = term.application_method
            wizard.subject_to_vat_14 = term.subject_to_vat_14
            wizard.create_credit_note = term.application_method == 'on_occurrence'
            if term.account_id:
                wizard.account_id = term.account_id
            if term.analytic_distribution:
                wizard.analytic_distribution = term.analytic_distribution
            elif wizard.contract_id.analytic_distribution:
                wizard.analytic_distribution = wizard.contract_id.analytic_distribution
            if term.calculation_method == 'percentage':
                wizard.value_type = 'percentage'
            elif term.calculation_method == 'fixed':
                wizard.value_type = 'fixed'

    @api.constrains('date', 'date_to', 'rate', 'fixed_amount', 'value_type')
    def _check_dates_and_values(self):
        for wizard in self:
            contract = wizard.contract_id
            effective_end = wizard.date_to or wizard.date
            if effective_end < wizard.date:
                raise ValidationError(self.env._("تاريخ النهاية يجب أن يكون أكبر من أو يساوي التاريخ."))
            if contract.date_start and (wizard.date < contract.date_start or effective_end > contract.date_end):
                raise ValidationError(self.env._(
                    "يجب أن يكون التاريخ داخل فترة العقد (%s - %s).",
                    contract.date_start,
                    contract.date_end,
                ))
            if wizard.value_type == 'percentage' and not (0.0 <= wizard.rate <= 100.0):
                raise ValidationError(self.env._("النسبة يجب أن تكون بين 0 و 100."))
            if wizard.value_type == 'fixed' and wizard.fixed_amount < 0.0:
                raise ValidationError(self.env._("القيمة الثابتة لا يمكن أن تكون سالبة."))

    def action_confirm(self):
        self.ensure_one()
        if not (
            self.env.user.has_group('customer_contracts.group_contract_accountant')
            or self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            raise AccessError(self.env._("تسجيل البنود متاح فقط لمحاسب العقود أو مدير العقود."))
        contract = self.contract_id
        if contract.state != 'running':
            raise UserError(self.env._("يمكن تسجيل البنود فقط على العقود السارية."))

        effective_end = self.date_to or self.date
        line = self.env['customer.contract.line'].with_context(skip_contract_lock_check=True).create({
            'contract_id': contract.id,
            'term_id': self.term_id.id,
            'application_method': self.application_method,
            'frequency': 'once',
            'value_type': self.value_type,
            'rate': self.rate if self.value_type == 'percentage' else 0.0,
            'fixed_amount': self.fixed_amount if self.value_type == 'fixed' else 0.0,
            'date_from': self.date,
            'date_to': effective_end,
            'account_id': self.account_id.id,
            'analytic_distribution': self.analytic_distribution or contract.analytic_distribution,
            'subject_to_vat_14': self.subject_to_vat_14,
            'is_on_occurrence': True,
            'source_reference': self.reference,
            'notes': self.notes,
        })

        contract.message_post(
            body=self.env._(
                "تم تسجيل بند جديد على العقد: %(term)s (مرجع: %(ref)s)",
                term=self.term_id.name,
                ref=self.reference or '-',
            )
        )

        if self.create_credit_note:
            cn_amount = self.computed_amount
            if self.currency_id.is_zero(cn_amount) or cn_amount <= 0.0:
                raise UserError(self.env._("يرجى إدخال قيمة موجبة (أو أساس نسبة موجب) لإصدار الإشعار الدائن المسودة."))
            credit_note = line._create_draft_credit_note(
                amount=cn_amount,
                invoice_date=self.date,
                reference=self.reference,
            )
            return {
                'type': 'ir.actions.act_window',
                'name': self.env._('إشعار دائن مسودة'),
                'res_model': 'account.move',
                'res_id': credit_note.id,
                'view_mode': 'form',
                'target': 'current',
            }
        return {'type': 'ir.actions.act_window_close'}

