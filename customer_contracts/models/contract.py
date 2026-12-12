from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from .contract_term import (
    CONTRACT_APPLICATION_METHODS,
    CONTRACT_FREQUENCIES,
)


ANNUALIZATION_MULTIPLIERS = {
    'once': 1.0,
    'every_time': 1.0,
    'monthly': 12.0,
    'quarterly': 4.0,
    'semi_annual': 2.0,
    'yearly': 1.0,
}

FREQUENCY_MONTHS = {
    'monthly': 1,
    'quarterly': 3,
    'semi_annual': 6,
    'yearly': 12,
}


class CustomerContract(models.Model):
    _name = 'customer.contract'
    _description = 'عقد عميل (Customer Contract)'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'analytic.mixin']
    _order = 'date_start desc, id desc'
    _check_company_auto = True

    @api.model
    def _default_currency_id(self):
        egp = self.env.ref('base.EGP', raise_if_not_found=False)
        if egp and egp.active:
            return egp
        return self.env.company.currency_id

    name = fields.Char(
        string='رقم العقد',
        required=True,
        copy=False,
        readonly=True,
        default=lambda self: self.env._('جديد'),
        tracking=True,
        index='trigram',
    )
    contract_title = fields.Char(
        string='وصف العقد',
        tracking=True,
        help='عنوان مختصر للعقد مثل: عقد توريد 2027',
    )
    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='العميل',
        required=True,
        tracking=True,
        index=True,
        domain="[('parent_id', '=', False)]",
    )
    branch_ids = fields.Many2many(
        comodel_name='res.partner',
        relation='customer_contract_branch_rel',
        column1='contract_id',
        column2='branch_id',
        string='الفروع المشمولة',
        domain="[('parent_id', '=', partner_id)]",
        help='اتركه فارغاً ليشمل كل فروع العميل.',
    )
    date_start = fields.Date(
        string='تاريخ بداية العقد',
        required=True,
        default=fields.Date.context_today,
        tracking=True,
    )
    date_end = fields.Date(
        string='تاريخ نهاية العقد',
        required=True,
        tracking=True,
    )
    state = fields.Selection(
        selection=[
            ('draft', 'مسودة'),
            ('running', 'ساري'),
            ('expired', 'منتهي'),
            ('cancelled', 'ملغي'),
        ],
        string='الحالة',
        required=True,
        default='draft',
        copy=False,
        tracking=True,
    )
    auto_renew = fields.Boolean(
        string='تجديد تلقائي',
        default=False,
        tracking=True,
        help='عند التفعيل يتم إرسال تنبيه قبل تاريخ الانتهاء بـ 30 يوماً.',
    )
    renewal_notified = fields.Boolean(
        string='تم إرسال تنبيه التجديد',
        copy=False,
        default=False,
    )
    previous_contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد السابق',
        domain="[('partner_id', '=', partner_id), ('id', '!=', id)]",
        tracking=True,
        copy=False,
    )
    amendment_ids = fields.One2many(
        comodel_name='customer.contract',
        inverse_name='previous_contract_id',
        string='الملاحق / التجديدات',
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='الشركة',
        required=True,
        default=lambda self: self.env.company,
        tracking=True,
        index=True,
    )
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='العملة',
        required=True,
        default=_default_currency_id,
        tracking=True,
    )
    payment_term_id = fields.Many2one(
        comodel_name='account.payment.term',
        string='شروط السداد',
        check_company=True,
        tracking=True,
    )
    pricelist_id = fields.Many2one(
        comodel_name='product.pricelist',
        string='قائمة الأسعار',
        check_company=True,
        tracking=True,
    )
    user_id = fields.Many2one(
        comodel_name='res.users',
        string='المندوب / مسؤول الحساب',
        default=lambda self: self.env.user,
        tracking=True,
    )
    annual_target = fields.Monetary(
        string='التارجت السنوي',
        currency_field='currency_id',
        tracking=True,
    )
    estimated_discount_pct = fields.Float(
        string='نسبة الخصومات التقديرية (%)',
        digits='Discount',
        default=0.0,
        tracking=True,
        help='النسبة التقديرية للخصومات وتُغلق تلقائياً بمجرد تفعيل العقد.',
    )
    actual_discount_pct = fields.Float(
        string='نسبة الخصومات الفعلية (%)',
        digits=(16, 4),
        compute='_compute_discount_risk',
        store=True,
    )
    is_at_risk = fields.Boolean(
        string='مهدد بالخسارة',
        compute='_compute_discount_risk',
        store=True,
        index=True,
    )
    risk_status = fields.Selection(
        selection=[
            ('safe', 'سليم'),
            ('at_risk', 'مهدد بالخسارة'),
        ],
        string='حالة الخصومات',
        compute='_compute_discount_risk',
        store=True,
    )
    signed_contract_file = fields.Binary(
        string='صورة العقد الموقعة',
        attachment=True,
    )
    signed_contract_filename = fields.Char(string='اسم ملف العقد')
    notes = fields.Html(string='ملاحظات')

    line_ids = fields.One2many(
        comodel_name='customer.contract.line',
        inverse_name='contract_id',
        string='بنود العقد',
        copy=True,
    )

    total_invoice_discount_pct = fields.Float(
        string='إجمالي نسب الخصم على الفاتورة (%)',
        compute='_compute_contract_totals',
        store=True,
        digits='Discount',
    )
    total_annual_fixed_commitments = fields.Monetary(
        string='إجمالي الالتزامات الثابتة السنوية',
        currency_field='currency_id',
        compute='_compute_contract_totals',
        store=True,
    )
    total_applied_amount = fields.Monetary(
        string='إجمالي المطبّق فعلاً',
        currency_field='currency_id',
        compute='_compute_contract_totals',
        store=True,
    )
    days_remaining = fields.Integer(
        string='الأيام المتبقية',
        compute='_compute_days_remaining',
    )

    sale_order_ids = fields.One2many(
        comodel_name='sale.order',
        inverse_name='contract_id',
        string='أوامر البيع',
    )
    move_ids = fields.One2many(
        comodel_name='account.move',
        inverse_name='contract_id',
        string='الفواتير والإشعارات',
    )
    journal_line_ids = fields.One2many(
        comodel_name='account.move.line',
        inverse_name='contract_id',
        string='سطور القيود المطبقة',
    )

    sale_order_count = fields.Integer(compute='_compute_smart_counts')
    invoice_count = fields.Integer(compute='_compute_smart_counts')
    credit_note_count = fields.Integer(compute='_compute_smart_counts')
    applied_journal_item_count = fields.Integer(compute='_compute_smart_counts')
    can_edit_contract = fields.Boolean(compute='_compute_can_edit_contract')

    def _compute_can_edit_contract(self):
        is_manager = self.env.user.has_group('customer_contracts.group_contract_manager')
        for contract in self:
            contract.can_edit_contract = contract.state == 'draft' or is_manager

    _date_range_check = models.Constraint(
        "CHECK (date_end > date_start)",
        "تاريخ نهاية العقد يجب أن يكون بعد تاريخ البداية.",
    )
    _annual_target_check = models.Constraint(
        "CHECK (annual_target IS NULL OR annual_target >= 0)",
        "التارجت السنوي لا يمكن أن يكون سالباً.",
    )

    @api.depends('name', 'contract_title')
    def _compute_display_name(self):
        for rec in self:
            if rec.contract_title:
                rec.display_name = f"{rec.name} — {rec.contract_title}"
            else:
                rec.display_name = rec.name or ''

    @api.depends(
        'line_ids.application_method',
        'line_ids.value_type',
        'line_ids.rate',
        'line_ids.fixed_amount',
        'line_ids.frequency',
        'line_ids.applied_amount',
    )
    def _compute_contract_totals(self):
        for contract in self:
            inv_disc = 0.0
            annual_fixed = 0.0
            applied_total = 0.0
            for line in contract.line_ids:
                if line.application_method == 'on_invoice_line' and line.value_type == 'percentage':
                    inv_disc += line.rate
                if line.value_type == 'fixed':
                    multiplier = ANNUALIZATION_MULTIPLIERS.get(line.frequency or 'once', 1.0)
                    annual_fixed += line.fixed_amount * multiplier
                applied_total += line.applied_amount
            contract.total_invoice_discount_pct = min(inv_disc, 100.0)
            contract.total_annual_fixed_commitments = annual_fixed
            contract.total_applied_amount = applied_total

    @api.model
    def _count_inclusive_months(self, date_from, date_to):
        if not date_from or not date_to or date_to < date_from:
            return 0
        return (date_to.year - date_from.year) * 12 + (date_to.month - date_from.month) + 1

    def _compute_period_discount_analysis(self, date_from, date_to):
        """Return detailed discount vs. sales analysis matching the Excel specification."""
        self.ensure_one()
        months = self._count_inclusive_months(date_from, date_to)
        fixed_lines = self.line_ids.filtered(lambda l: l.value_type == 'fixed')
        pct_lines = self.line_ids.filtered(lambda l: l.value_type == 'percentage')

        total_fixed = sum(fixed_lines.mapped('fixed_amount'))
        monthly_share = total_fixed / 12.0 if total_fixed else 0.0
        period_fixed_share = monthly_share * months

        # Sum untaxed sales from confirmed sale orders in the selected period
        so_domain = [
            ('company_id', '=', self.company_id.id),
            ('partner_id', 'child_of', self.partner_id.commercial_partner_id.id),
            ('state', 'in', ('sale', 'done')),
            ('date_order', '>=', fields.Datetime.to_datetime(date_from)),
            ('date_order', '<=', fields.Datetime.to_datetime(date_to).replace(hour=23, minute=59, second=59)),
        ]
        orders = self.env['sale.order'].search(so_domain)
        total_sales = 0.0
        for order in orders:
            amt = order.amount_untaxed
            if order.currency_id and self.currency_id and order.currency_id != self.currency_id:
                amt = order.currency_id._convert(
                    amt, self.currency_id, self.company_id, order.date_order.date()
                )
            total_sales += amt

        fixed_pct = (period_fixed_share / total_sales * 100.0) if total_sales > 0 else 0.0
        lines_pct = sum(pct_lines.mapped('rate'))
        actual_pct = fixed_pct + lines_pct
        estimated_pct = self.estimated_discount_pct or 0.0
        is_at_risk = (actual_pct > estimated_pct) if estimated_pct > 0 else False

        return {
            'months': months,
            'total_fixed': total_fixed,
            'monthly_share': monthly_share,
            'period_fixed_share': period_fixed_share,
            'total_sales': total_sales,
            'fixed_pct': fixed_pct,
            'lines_pct': lines_pct,
            'actual_pct': actual_pct,
            'estimated_pct': estimated_pct,
            'is_at_risk': is_at_risk,
            'orders': orders,
        }

    @api.depends(
        'date_start',
        'date_end',
        'partner_id',
        'estimated_discount_pct',
        'line_ids.value_type',
        'line_ids.fixed_amount',
        'line_ids.rate',
        'sale_order_ids.state',
        'sale_order_ids.amount_untaxed',
        'sale_order_ids.date_order',
    )
    def _compute_discount_risk(self):
        for contract in self:
            if not contract.partner_id or not contract.date_start or not contract.date_end:
                contract.actual_discount_pct = 0.0
                contract.is_at_risk = False
                contract.risk_status = 'safe'
                continue
            analysis = contract._compute_period_discount_analysis(contract.date_start, contract.date_end)
            contract.actual_discount_pct = analysis['actual_pct']
            contract.is_at_risk = analysis['is_at_risk']
            contract.risk_status = 'at_risk' if analysis['is_at_risk'] else 'safe'

    @api.depends('date_end', 'state')
    def _compute_days_remaining(self):
        today = fields.Date.context_today(self)
        for contract in self:
            if contract.date_end and contract.state == 'running':
                contract.days_remaining = (contract.date_end - today).days
            else:
                contract.days_remaining = 0

    @api.depends('sale_order_ids', 'move_ids.move_type', 'journal_line_ids.parent_state', 'journal_line_ids.contract_line_id')
    def _compute_smart_counts(self):
        for contract in self:
            contract.sale_order_count = len(contract.sale_order_ids)
            contract.invoice_count = len(contract.move_ids.filtered(lambda m: m.move_type in ('out_invoice', 'out_receipt')))
            contract.credit_note_count = len(contract.move_ids.filtered(lambda m: m.move_type == 'out_refund'))
            contract.applied_journal_item_count = len(
                contract.journal_line_ids.filtered(
                    lambda aml: aml.contract_line_id and aml.parent_state == 'posted'
                )
            )

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        for contract in self:
            if contract.partner_id:
                contract.branch_ids = contract.branch_ids.filtered(
                    lambda b: b.parent_id == contract.partner_id
                )
                if not contract.payment_term_id and contract.partner_id.property_payment_term_id:
                    contract.payment_term_id = contract.partner_id.property_payment_term_id
                if not contract.pricelist_id and contract.partner_id.property_product_pricelist:
                    contract.pricelist_id = contract.partner_id.property_product_pricelist
            else:
                contract.branch_ids = [Command.clear()]

    @api.constrains('partner_id', 'branch_ids', 'date_start', 'date_end', 'state', 'company_id')
    def _check_no_overlapping_running_contracts(self):
        for contract in self:
            if contract.date_start and contract.date_end and contract.date_end <= contract.date_start:
                raise ValidationError(self.env._("تاريخ نهاية العقد يجب أن يكون بعد تاريخ البداية."))
            if contract.state != 'running':
                continue
            domain = Domain([
                ('id', '!=', contract.id),
                ('partner_id', '=', contract.partner_id.commercial_partner_id.id),
                ('company_id', '=', contract.company_id.id),
                ('state', '=', 'running'),
                ('date_start', '<=', contract.date_end),
                ('date_end', '>=', contract.date_start),
            ])
            candidates = self.search(domain)
            my_branches = set(contract.branch_ids.ids)
            for other in candidates:
                other_branches = set(other.branch_ids.ids)
                # Empty branch_ids means the contract covers all customer branches.
                if not my_branches or not other_branches or (my_branches & other_branches):
                    raise ValidationError(self.env._(
                        "لا يمكن تفعيل أكثر من عقد ساري لنفس العميل (%s) أو لنفس الفرع في فترة متداخلة مع العقد %s.",
                        contract.partner_id.display_name,
                        other.name,
                    ))

    @api.model_create_multi
    def create(self, vals_list):
        draft_label = self.env._('جديد')
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') in ('New', 'جديد', draft_label):
                vals['name'] = self.env['ir.sequence'].next_by_code('customer.contract.seq') or 'CT'
        return super().create(vals_list)

    def write(self, vals):
        allowed_system_fields = {
            'renewal_notified',
            'message_main_attachment_id',
            'total_invoice_discount_pct',
            'total_annual_fixed_commitments',
            'total_applied_amount',
            'actual_discount_pct',
            'is_at_risk',
            'risk_status',
        }
        if (
            not self.env.context.get('skip_contract_lock_check')
            and not self.env.su
            and 'estimated_discount_pct' in vals
        ):
            confirmed = self.filtered(lambda c: c.state != 'draft')
            if confirmed:
                raise AccessError(self.env._(
                    "لا يمكن تعديل نسبة الخصومات التقديرية بعد تفعيل العقد (%s).",
                    ', '.join(confirmed.mapped('name')),
                ))
        if (
            not self.env.context.get('skip_contract_lock_check')
            and not self.env.su
            and (set(vals.keys()) - allowed_system_fields)
            and not self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            locked_contracts = self.filtered(lambda c: c.state != 'draft')
            if locked_contracts:
                raise AccessError(self.env._(
                    "لا يمكن تعديل العقد (%s) بعد تفعيله إلا بصلاحية مدير العقود أو عبر إنشاء ملحق جديد.",
                    ', '.join(locked_contracts.mapped('name')),
                ))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            non_draft = self.filtered(lambda c: c.state != 'draft')
            if non_draft:
                raise UserError(self.env._("لا يمكن حذف عقد غير مسودة. يمكنك إلغاؤه بدلاً من الحذف."))
        return super().unlink()

    # ------------------------------------------------------------------
    # State actions
    # ------------------------------------------------------------------
    def action_activate(self):
        if not (
            self.env.user.has_group('customer_contracts.group_contract_accountant')
            or self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            raise AccessError(self.env._("تفعيل العقد متاح فقط لمحاسب العقود أو مدير العقود."))
        for contract in self:
            if contract.state != 'draft':
                raise UserError(self.env._("يمكن تفعيل العقود في حالة مسودة فقط."))
            if not contract.line_ids:
                raise UserError(self.env._("يرجى إضافة بند واحد على الأقل قبل تفعيل العقد."))
            contract.with_context(skip_contract_lock_check=True).write({'state': 'running'})
            contract._sync_partner_commercial_terms()
        return True

    def _sync_partner_commercial_terms(self):
        """Reflect payment term / pricelist onto general customer when contract applies to all branches."""
        self.ensure_one()
        if self.branch_ids:
            return
        partner = self.partner_id.commercial_partner_id.with_company(self.company_id)
        partner_vals = {}
        if self.payment_term_id:
            partner_vals['property_payment_term_id'] = self.payment_term_id.id
        if self.pricelist_id:
            partner_vals['property_product_pricelist'] = self.pricelist_id.id
        if partner_vals:
            partner.sudo().write(partner_vals)

    def action_cancel(self):
        if not (
            self.env.user.has_group('customer_contracts.group_contract_accountant')
            or self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            raise AccessError(self.env._("إلغاء العقد متاح لمحاسب العقود أو مدير العقود فقط."))
        for contract in self:
            if contract.state not in ('draft', 'running'):
                raise UserError(self.env._("لا يمكن إلغاء عقد في هذه الحالة."))
            contract.with_context(skip_contract_lock_check=True).write({'state': 'cancelled'})
        return True

    def action_expire(self):
        if not (
            self.env.user.has_group('customer_contracts.group_contract_accountant')
            or self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            raise AccessError(self.env._("إنهاء العقد متاح لمحاسب العقود أو مدير العقود فقط."))
        for contract in self:
            if contract.state != 'running':
                raise UserError(self.env._("يمكن إنهاء العقود السارية فقط."))
            contract.with_context(skip_contract_lock_check=True).write({'state': 'expired'})
        return True

    def action_reset_draft(self):
        if not (
            self.env.user.has_group('customer_contracts.group_contract_accountant')
            or self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            raise AccessError(self.env._("إعادة العقد لمسودة متاح لمحاسب العقود أو مدير العقود فقط."))
        for contract in self:
            if contract.state not in ('cancelled', 'expired'):
                raise UserError(self.env._("يمكن إعادة العقود الملغاة أو المنتهية فقط إلى مسودة."))
            contract.with_context(skip_contract_lock_check=True).write({'state': 'draft'})
        return True

    def action_create_amendment(self):
        """Create a draft renewal/amendment contract linked to this contract."""
        self.ensure_one()
        new_start = (self.date_end + timedelta(days=1)) if self.state == 'expired' else fields.Date.context_today(self)
        new_end = new_start + relativedelta(years=1) - timedelta(days=1)
        line_commands = [
            Command.create({
                'sequence': line.sequence,
                'term_id': line.term_id.id,
                'application_method': line.application_method,
                'frequency': line.frequency,
                'value_type': line.value_type,
                'rate': line.rate,
                'fixed_amount': line.fixed_amount,
                'date_from': new_start,
                'date_to': new_end,
                'account_id': line.account_id.id,
                'analytic_distribution': line.analytic_distribution,
                'subject_to_vat_14': line.subject_to_vat_14,
                'is_target_based': line.is_target_based,
                'target_amount': line.target_amount,
                'notes': line.notes,
            })
            for line in self.line_ids
            if not line.is_on_occurrence
        ]
        copy_contract = self.copy({
            'name': self.env._('جديد'),
            'state': 'draft',
            'previous_contract_id': self.id,
            'date_start': new_start,
            'date_end': new_end,
            'renewal_notified': False,
            'line_ids': line_commands,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('ملحق / تجديد عقد'),
            'res_model': 'customer.contract',
            'res_id': copy_contract.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_open_record_term_wizard(self):
        self.ensure_one()
        if self.state != 'running':
            raise UserError(self.env._("تسجيل بند عند الحدوث متاح فقط للعقود السارية."))
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('تسجيل بند على العقد'),
            'res_model': 'customer.contract.record.term.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_contract_id': self.id,
                'default_date': max(self.date_start, min(fields.Date.context_today(self), self.date_end)),
            },
        }

    def action_generate_periodic_credit_notes(self):
        """Manual trigger for accountants to generate pending draft periodic credit notes."""
        self.ensure_one()
        if self.state != 'running':
            raise UserError(self.env._("توليد الإشعارات الدورية متاح فقط للعقود السارية."))
        created = self._generate_periodic_credit_notes(include_ongoing=False)
        if not created:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'type': 'info',
                    'title': self.env._('الإشعارات الدورية'),
                    'message': self.env._('لا توجد فترات مكتملة مستحقة لإصدار إشعارات دائنة جديدة حالياً.'),
                    'sticky': False,
                },
            }
        action = self.env['ir.actions.actions']._for_xml_id('account.action_move_out_refund_type')
        if len(created) == 1:
            action.update({'view_mode': 'form', 'views': [(False, 'form')], 'res_id': created.id})
        else:
            action['domain'] = [('id', 'in', created.ids)]
        return action

    # ------------------------------------------------------------------
    # Smart button actions
    # ------------------------------------------------------------------
    def action_view_sale_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('sale.action_orders')
        action['domain'] = [('contract_id', '=', self.id)]
        action['context'] = {'default_contract_id': self.id, 'default_partner_id': self.partner_id.id}
        return action

    def action_view_invoices(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('account.action_move_out_invoice_type')
        action['domain'] = [('contract_id', '=', self.id), ('move_type', 'in', ('out_invoice', 'out_receipt'))]
        action['context'] = {'default_move_type': 'out_invoice', 'default_contract_id': self.id, 'default_partner_id': self.partner_id.id}
        return action

    def action_view_credit_notes(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('account.action_move_out_refund_type')
        action['domain'] = [('contract_id', '=', self.id), ('move_type', '=', 'out_refund')]
        action['context'] = {'default_move_type': 'out_refund', 'default_contract_id': self.id, 'default_partner_id': self.partner_id.id}
        return action

    def action_view_applied_journal_items(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('الخصومات والبنود المطبقة - %s', self.name),
            'res_model': 'account.move.line',
            'view_mode': 'list,pivot,graph,form',
            'domain': [('contract_id', '=', self.id), ('contract_line_id', '!=', False)],
            'context': {'search_default_posted': 1},
        }

    # ------------------------------------------------------------------
    # Lookup & Business Helpers
    # ------------------------------------------------------------------
    @api.model
    def _pick_best_contract(self, candidates, partner, branch=None):
        """Select the best matching contract from candidates, preferring branch-specific contracts."""
        if not candidates:
            return self.env['customer.contract']
        effective_branch = branch or (partner if partner and partner.parent_id else False)
        if effective_branch:
            branch_match = candidates.filtered(lambda c: effective_branch in c.branch_ids)
            if branch_match:
                return branch_match[:1]
        general_match = candidates.filtered(lambda c: not c.branch_ids)
        return general_match[:1] if general_match else candidates[:1]

    @api.model
    def _find_active_contract(self, partner, company=None, target_date=None, branch=None):
        """Find the running contract for a partner/company/date, prioritizing branch-specific contracts."""
        if not partner:
            return self.env['customer.contract']
        company = company or self.env.company
        target_date = target_date or fields.Date.context_today(self)
        commercial_partner = partner.commercial_partner_id
        candidates = self.search([
            ('partner_id', '=', commercial_partner.id),
            ('company_id', '=', company.id),
            ('state', '=', 'running'),
            ('date_start', '<=', target_date),
            ('date_end', '>=', target_date),
        ], order='date_start desc, id desc')
        return self._pick_best_contract(candidates, partner, branch=branch)

    @api.model
    def _find_running_contract(self, partner, company=None, target_date=None, branch=None):
        """Find active contract for target_date, falling back to any running contract for the partner."""
        contract = self._find_active_contract(
            partner=partner,
            company=company,
            target_date=target_date,
            branch=branch,
        )
        if contract or not partner:
            return contract
        company = company or self.env.company
        commercial_partner = partner.commercial_partner_id
        partner_ids = list({commercial_partner.id, partner.id})
        candidates = self.search([
            ('partner_id', 'in', partner_ids),
            ('company_id', '=', company.id),
            ('state', '=', 'running'),
        ], order='date_start desc, id desc')
        return self._pick_best_contract(candidates, partner, branch=branch)

    def _get_active_invoice_discount_lines(self, target_date=None):
        self.ensure_one()
        target_date = target_date or fields.Date.context_today(self)
        return self.line_ids.filtered(
            lambda l: (
                (l.calculation_basis == 'invoices' or l.application_method == 'on_invoice_line')
                and l.value_type == 'percentage'
                and l.state != 'used'
                and (not l.date_from or l.date_from <= target_date)
                and (not l.date_to or l.date_to >= target_date)
            )
        )

    def _get_collection_discount_lines(self, target_date=None):
        """Return collection-only unused lines active on target_date (never invoice-basis lines)."""
        self.ensure_one()
        target_date = target_date or fields.Date.context_today(self)
        collection_lines = self.line_ids.filtered(
            lambda l: (
                l.calculation_basis == 'collected_amount'
                and l.application_method == 'on_collection'
                and l.state != 'used'
            )
        )
        dated_lines = collection_lines.filtered(
            lambda l: (not l.date_from or l.date_from <= target_date)
            and (not l.date_to or l.date_to >= target_date)
        )
        if dated_lines:
            return dated_lines
        in_contract_period = (
            (not self.date_start or self.date_start <= target_date)
            and (not self.date_end or self.date_end >= target_date)
        )
        return self.env['customer.contract.line'] if in_contract_period else collection_lines

    def _get_partner_sales_metrics(self, date_from, date_to):
        """Compute posted gross sales, returns, net sales, and collected amount in contract currency."""
        self.ensure_one()
        commercial_partner = self.partner_id.commercial_partner_id
        move_domain = [
            ('company_id', '=', self.company_id.id),
            ('state', '=', 'posted'),
            ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('commercial_partner_id', '=', commercial_partner.id),
            ('invoice_date', '>=', date_from),
            ('invoice_date', '<=', date_to),
            ('contract_line_id', '=', False),
        ]
        if self.branch_ids:
            branch_ids = self.branch_ids.ids
            move_domain = Domain(move_domain) & (
                Domain([('partner_shipping_id', 'in', branch_ids)])
                | Domain([('partner_id', 'in', branch_ids)])
            )
        moves = self.env['account.move'].search(move_domain)
        company_currency = self.company_id.currency_id
        gross_sales = 0.0
        returns = 0.0
        collected_amount = 0.0
        for move in moves:
            conv_date = move.invoice_date or move.date or fields.Date.context_today(self)
            untaxed = move.amount_untaxed_signed
            if company_currency != self.currency_id:
                untaxed = company_currency._convert(
                    untaxed, self.currency_id, self.company_id, conv_date
                )
            if move.move_type == 'out_invoice':
                gross_sales += untaxed
                paid_in_move_curr = max(0.0, move.amount_total - move.amount_residual)
                if move.currency_id != self.currency_id:
                    paid_in_contract_curr = move.currency_id._convert(
                        paid_in_move_curr, self.currency_id, self.company_id, conv_date
                    )
                else:
                    paid_in_contract_curr = paid_in_move_curr
                collected_amount += paid_in_contract_curr
            else:
                returns += abs(untaxed)
        return {
            'gross_sales': gross_sales,
            'returns': returns,
            'net_sales': gross_sales - returns,
            'collected_amount': collected_amount,
            'moves': moves,
        }

    def _generate_periodic_credit_notes(self, include_ongoing=False):
        """Create draft credit notes (out_refund) for completed periodic contract line periods."""
        today = fields.Date.context_today(self)
        AccountMove = self.env['account.move']
        created_moves = AccountMove
        for contract in self.filtered(lambda c: c.state == 'running'):
            periodic_lines = contract.line_ids.filtered(
                lambda l: l.application_method == 'periodic_credit_note'
            )
            for line in periodic_lines:
                periods = line._get_periods()
                for period_start, period_end in periods:
                    if not include_ongoing and period_end >= today:
                        continue
                    existing = AccountMove.search([
                        ('contract_line_id', '=', line.id),
                        ('contract_period_start', '=', period_start),
                        ('contract_period_end', '=', period_end),
                        ('move_type', '=', 'out_refund'),
                        ('state', '!=', 'cancel'),
                    ], limit=1)
                    if existing:
                        continue

                    metrics = contract._get_partner_sales_metrics(period_start, period_end)
                    if line.is_target_based:
                        target = line.target_amount or contract.annual_target
                        if target and metrics['net_sales'] < target:
                            continue

                    if line.value_type == 'fixed':
                        amount = line.fixed_amount
                    else:
                        if line.calculation_basis == 'gross_sales':
                            base = metrics['gross_sales']
                        else:
                            base = metrics['net_sales']
                        amount = base * (line.rate / 100.0)

                    amount = contract.currency_id.round(amount)
                    if contract.currency_id.is_zero(amount) or amount < 0:
                        continue

                    credit_note = line._create_draft_credit_note(
                        amount=amount,
                        period_start=period_start,
                        period_end=period_end,
                    )
                    created_moves |= credit_note
        return created_moves

    # ------------------------------------------------------------------
    # Crons
    # ------------------------------------------------------------------
    @api.model
    def _cron_check_contracts_expiry_and_renewal(self):
        today = fields.Date.context_today(self)
        expired = self.search([
            ('state', '=', 'running'),
            ('date_end', '<', today),
        ])
        if expired:
            expired.with_context(skip_contract_lock_check=True).write({'state': 'expired'})
            for contract in expired:
                contract.message_post(
                    body=self.env._("تم تحويل العقد إلى منتهي تلقائياً لانتهاء تاريخ السريان (%s).", contract.date_end)
                )

        reminder_horizon = today + timedelta(days=30)
        to_notify = self.search([
            ('state', '=', 'running'),
            ('auto_renew', '=', True),
            ('renewal_notified', '=', False),
            ('date_end', '>=', today),
            ('date_end', '<=', reminder_horizon),
        ])
        todo_type = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        for contract in to_notify:
            responsible = contract.user_id or self.env.user
            summary = self.env._("تنبيه تجديد عقد عميل: %s", contract.name)
            note = self.env._(
                "العقد %(name)s للعميل %(partner)s سينتهي بتاريخ %(end_date)s ومفعّل له التجديد التلقائي.",
                name=contract.name,
                partner=contract.partner_id.display_name,
                end_date=contract.date_end,
            )
            if todo_type:
                contract.activity_schedule(
                    activity_type_id=todo_type.id,
                    date_deadline=contract.date_end,
                    summary=summary,
                    note=note,
                    user_id=responsible.id,
                )
            contract.message_post(body=note)
            contract.with_context(skip_contract_lock_check=True).write({'renewal_notified': True})

    @api.model
    def _cron_generate_periodic_credit_notes(self):
        running_contracts = self.search([('state', '=', 'running')])
        running_contracts._generate_periodic_credit_notes(include_ongoing=False)
        # Also refresh usage states for recurring lines whose date_to has passed,
        # and recompute discount risk ratios.
        all_lines = running_contracts.mapped('line_ids')
        if all_lines:
            all_lines._compute_usage_state()
        running_contracts._compute_discount_risk()


class CustomerContractLine(models.Model):
    _name = 'customer.contract.line'
    _description = 'سطر بند العقد (Contract Line)'
    _inherit = ['analytic.mixin']
    _order = 'sequence, id'
    _check_company_auto = True

    sequence = fields.Integer(string='الترتيب', default=10)
    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد',
        required=True,
        ondelete='cascade',
        index=True,
    )
    company_id = fields.Many2one(related='contract_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='contract_id.currency_id', store=True)
    partner_id = fields.Many2one(related='contract_id.partner_id', store=True, index=True)
    contract_state = fields.Selection(related='contract_id.state', store=True)

    term_id = fields.Many2one(
        comodel_name='customer.contract.term',
        string='البند',
        required=True,
        ondelete='restrict',
        index=True,
    )
    category_id = fields.Many2one(
        comodel_name='customer.contract.term.category',
        related='term_id.category_id',
        string='التصنيف',
        store=True,
        readonly=True,
    )
    calculation_basis = fields.Selection(
        related='term_id.calculation_basis',
        string='أساس الحساب',
        store=True,
        readonly=True,
    )
    term_calculation_method = fields.Selection(related='term_id.calculation_method')
    application_method = fields.Selection(
        selection=CONTRACT_APPLICATION_METHODS,
        string='طريقة التطبيق',
        required=True,
        default='on_collection',
    )
    frequency = fields.Selection(
        selection=CONTRACT_FREQUENCIES,
        string='التكرار',
        required=True,
        default='once',
    )
    value_type = fields.Selection(
        selection=[
            ('percentage', 'نسبة'),
            ('fixed', 'قيمة'),
        ],
        string='نوع القيمة',
        required=True,
        default='percentage',
    )
    rate = fields.Float(
        string='النسبة %',
        digits='Discount',
        default=0.0,
    )
    fixed_amount = fields.Monetary(
        string='القيمة الثابتة',
        currency_field='currency_id',
        default=0.0,
    )
    date_from = fields.Date(
        string='من تاريخ',
        required=True,
    )
    date_to = fields.Date(
        string='إلى تاريخ',
        required=True,
    )
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='الحساب المحاسبي',
        check_company=True,
        domain="[('account_type', '!=', 'off_balance')]",
    )
    subject_to_vat_14 = fields.Boolean(string='يخضع لـ 14%', default=False)
    is_target_based = fields.Boolean(string='مرتبط بالتارجت', default=False)
    target_amount = fields.Monetary(
        string='التارجت المطلوب',
        currency_field='currency_id',
        help='إذا كان فارغاً يُستخدم التارجت السنوي للعقد.',
    )
    notes = fields.Char(string='ملحوظة')
    is_on_occurrence = fields.Boolean(string='بند عند الحدوث', default=False, copy=False)
    source_reference = fields.Char(string='المرجع', copy=False)

    journal_line_ids = fields.One2many(
        comodel_name='account.move.line',
        inverse_name='contract_line_id',
        string='سطور القيود المرتبطة',
    )
    applied_amount = fields.Monetary(
        string='قيمتها / المطبّق فعلاً',
        currency_field='currency_id',
        compute='_compute_applied_amounts',
        store=True,
    )
    remaining_amount = fields.Monetary(
        string='المتبقي',
        currency_field='currency_id',
        compute='_compute_applied_amounts',
        store=True,
    )
    state = fields.Selection(
        selection=[
            ('unused', 'غير مستخدم'),
            ('used', 'مستخدم'),
        ],
        string='الحالة',
        compute='_compute_usage_state',
        store=True,
        default='unused',
        index=True,
    )

    _rate_range_check = models.Constraint(
        "CHECK (rate >= 0 AND rate <= 100)",
        "النسبة يجب أن تكون بين 0 و 100.",
    )
    _fixed_amount_check = models.Constraint(
        "CHECK (fixed_amount >= 0)",
        "القيمة الثابتة لا يمكن أن تكون سالبة.",
    )
    _line_date_range_check = models.Constraint(
        "CHECK (date_to >= date_from)",
        "تاريخ نهاية البند يجب أن يكون أكبر من أو يساوي تاريخ البداية.",
    )

    @api.depends('contract_id.name', 'term_id.name')
    def _compute_display_name(self):
        for line in self:
            if line.contract_id and line.term_id:
                line.display_name = f"{line.contract_id.name} · {line.term_id.name}"
            elif line.term_id:
                line.display_name = line.term_id.name
            else:
                line.display_name = ''

    @api.depends(
        'value_type',
        'fixed_amount',
        'currency_id',
        'company_id',
        'journal_line_ids.parent_state',
        'journal_line_ids.balance',
        'journal_line_ids.amount_currency',
        'journal_line_ids.currency_id',
        'journal_line_ids.tax_line_id',
        'journal_line_ids.account_id.account_type',
        'journal_line_ids.date',
    )
    def _compute_applied_amounts(self):
        for line in self:
            contract_currency = line.currency_id or line.company_id.currency_id
            company_currency = line.company_id.currency_id
            posted_lines = line.journal_line_ids.filtered(
                lambda aml: (
                    aml.parent_state == 'posted'
                    and not aml.tax_line_id
                    and aml.account_id.account_type not in ('asset_receivable', 'liability_payable')
                )
            )
            total = 0.0
            for aml in posted_lines:
                if aml.currency_id == contract_currency:
                    total += aml.amount_currency
                elif company_currency and contract_currency:
                    total += company_currency._convert(
                        aml.balance,
                        contract_currency,
                        line.company_id,
                        aml.date or fields.Date.context_today(line),
                    )
                else:
                    total += aml.balance
            line.applied_amount = contract_currency.round(total) if contract_currency else total
            if line.value_type == 'fixed':
                line.remaining_amount = line.fixed_amount - line.applied_amount
            else:
                line.remaining_amount = 0.0

    def _is_single_use_line(self):
        self.ensure_one()
        return self.frequency == 'once'

    @api.depends(
        'application_method',
        'frequency',
        'date_to',
        'journal_line_ids',
        'journal_line_ids.parent_state',
        'journal_line_ids.tax_line_id',
        'journal_line_ids.account_id.account_type',
    )
    def _compute_usage_state(self):
        today = fields.Date.context_today(self)
        for line in self:
            if line.frequency == 'every_time':
                # Recurring line stays active until its end date passes.
                line.state = 'used' if (line.date_to and line.date_to < today) else 'unused'
                continue
            posted_uses = line.journal_line_ids.filtered(
                lambda aml: (
                    aml.parent_state == 'posted'
                    and not aml.tax_line_id
                    and aml.account_id.account_type not in ('asset_receivable', 'liability_payable')
                )
            )
            line.state = 'used' if posted_uses else 'unused'

    @api.onchange('term_id')
    def _onchange_term_id(self):
        for line in self:
            if not line.term_id:
                continue
            term = line.term_id
            if term.account_id:
                line.account_id = term.account_id
            if term.analytic_distribution:
                line.analytic_distribution = term.analytic_distribution
            elif line.contract_id.analytic_distribution:
                line.analytic_distribution = line.contract_id.analytic_distribution
            if term.calculation_method == 'percentage':
                line.value_type = 'percentage'
            elif term.calculation_method == 'fixed':
                line.value_type = 'fixed'
            if term.calculation_basis == 'invoices':
                line.application_method = 'on_invoice_line'
            elif term.calculation_basis == 'collected_amount':
                line.application_method = 'on_collection'
            if line.contract_id:
                if not line.date_from:
                    line.date_from = line.contract_id.date_start
                if not line.date_to:
                    line.date_to = line.contract_id.date_end

    @api.onchange('value_type')
    def _onchange_value_type(self):
        for line in self:
            if line.value_type == 'percentage':
                line.fixed_amount = 0.0
            else:
                line.rate = 0.0

    @api.constrains('rate', 'fixed_amount', 'value_type', 'date_from', 'date_to', 'contract_id')
    def _check_contract_line_values(self):
        for line in self:
            if line.value_type == 'percentage' and not (0.0 <= line.rate <= 100.0):
                raise ValidationError(self.env._("النسبة على البند %s يجب أن تكون بين 0 و 100.", line.term_id.name))
            if line.value_type == 'fixed' and line.fixed_amount < 0.0:
                raise ValidationError(self.env._("القيمة الثابتة على البند %s لا يمكن أن تكون سالبة.", line.term_id.name))
            if line.date_to < line.date_from:
                raise ValidationError(self.env._("تاريخ نهاية البند (%s) يجب أن يكون بعد أو يساوي تاريخ البداية.", line.term_id.name))
            if line.contract_id.date_start and line.date_from < line.contract_id.date_start:
                raise ValidationError(self.env._(
                    "تاريخ بداية البند (%s) يجب أن يكون داخل فترة العقد (%s - %s).",
                    line.term_id.name,
                    line.contract_id.date_start,
                    line.contract_id.date_end,
                ))
            if line.contract_id.date_end and line.date_to > line.contract_id.date_end:
                raise ValidationError(self.env._(
                    "تاريخ نهاية البند (%s) يجب أن يكون داخل فترة العقد (%s - %s).",
                    line.term_id.name,
                    line.contract_id.date_start,
                    line.contract_id.date_end,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        Term = self.env['customer.contract.term']
        Contract = self.env['customer.contract']
        for vals in vals_list:
            contract = Contract.browse(vals.get('contract_id')) if vals.get('contract_id') else Contract
            if (
                contract
                and contract.state != 'draft'
                and not self.env.context.get('skip_contract_lock_check')
                and not self.env.su
                and not self.env.user.has_group('customer_contracts.group_contract_manager')
            ):
                raise AccessError(self.env._("لا يمكن إضافة بنود لعقد غير مسودة إلا بصلاحية مدير العقود أو زر تسجيل بند."))
            term = Term.browse(vals.get('term_id')) if vals.get('term_id') else Term
            if term:
                if not vals.get('account_id') and term.account_id:
                    vals['account_id'] = term.account_id.id
                if not vals.get('analytic_distribution') and term.analytic_distribution:
                    vals['analytic_distribution'] = term.analytic_distribution
            if contract:
                vals.setdefault('date_from', contract.date_start)
                vals.setdefault('date_to', contract.date_end)
                if not vals.get('analytic_distribution') and contract.analytic_distribution:
                    vals['analytic_distribution'] = contract.analytic_distribution
        return super().create(vals_list)

    def write(self, vals):
        computed_only = {'applied_amount', 'remaining_amount', 'state'}
        if (
            not self.env.context.get('skip_contract_lock_check')
            and not self.env.su
            and (set(vals.keys()) - computed_only)
            and not self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            locked = self.filtered(lambda l: l.contract_id.state != 'draft')
            if locked:
                raise AccessError(self.env._("لا يمكن تعديل بنود عقد ساري إلا بصلاحية مدير العقود."))
        return super().write(vals)

    def unlink(self):
        if (
            not self.env.context.get('skip_contract_lock_check')
            and not self.env.su
            and not self.env.user.has_group('customer_contracts.group_contract_manager')
        ):
            locked = self.filtered(lambda l: l.contract_id.state != 'draft')
            if locked:
                raise AccessError(self.env._("لا يمكن حذف بنود عقد ساري إلا بصلاحية مدير العقود."))
        for line in self:
            if line.journal_line_ids.filtered(lambda aml: aml.parent_state == 'posted'):
                raise UserError(self.env._("لا يمكن حذف بند عقد مرتبط بقيود مرحّلة."))
        return super().unlink()

    def _get_periods(self):
        """Split [date_from, date_to] into period tuples according to line.frequency."""
        self.ensure_one()
        if not self.date_from or not self.date_to or self.date_from > self.date_to:
            return []
        if self.frequency == 'once':
            return [(self.date_from, self.date_to)]
        months = FREQUENCY_MONTHS.get(self.frequency, 1)
        periods = []
        current_start = self.date_from
        while current_start <= self.date_to:
            next_start = current_start + relativedelta(months=months)
            period_end = min(next_start - timedelta(days=1), self.date_to)
            periods.append((current_start, period_end))
            current_start = next_start
        return periods

    def _get_effective_account(self):
        self.ensure_one()
        return self.account_id or self.term_id.account_id

    def _get_effective_vat_tax(self, company=None):
        """Return the 14% VAT tax configured on the company or default 14% sale tax."""
        self.ensure_one()
        company = company or self.company_id or self.env.company
        if company.contract_vat_tax_id:
            return company.contract_vat_tax_id
        return self.env['account.tax'].search([
            *self.env['account.tax']._check_company_domain(company),
            ('type_tax_use', '=', 'sale'),
            ('amount_type', '=', 'percent'),
            ('amount', '=', 14.0),
        ], limit=1)

    def _create_draft_credit_note(self, amount, period_start=False, period_end=False, invoice_date=False, reference=False):
        """Create a draft out_refund Credit Note linked to this contract line."""
        self.ensure_one()
        contract = self.contract_id
        account = self._get_effective_account()
        if not account:
            raise UserError(self.env._(
                "يرجى تحديد الحساب المحاسبي على البند '%s' أو في إعدادات البنود الأساسية قبل إصدار الإشعار الدائن.",
                self.term_id.name,
            ))
        journal = self.env['account.journal'].search([
            *self.env['account.journal']._check_company_domain(contract.company_id),
            ('type', '=', 'sale'),
        ], limit=1)
        if not journal:
            raise UserError(self.env._("لم يتم العثور على دفتر يومية مبيعات للشركة %s.", contract.company_id.display_name))

        ref_parts = [contract.name, self.term_id.name]
        if period_start and period_end:
            ref_parts.append(f"{period_start} -> {period_end}")
        if reference:
            ref_parts.append(reference)
        ref_str = " | ".join(ref_parts)

        tax_ids = []
        if self.subject_to_vat_14:
            vat_tax = self._get_effective_vat_tax(contract.company_id)
            if vat_tax:
                tax_ids = [Command.set(vat_tax.ids)]

        line_vals = {
            'name': ref_str,
            'account_id': account.id,
            'quantity': 1.0,
            'price_unit': amount,
            'analytic_distribution': self.analytic_distribution or contract.analytic_distribution,
            'contract_id': contract.id,
            'contract_line_id': self.id,
        }
        if tax_ids:
            line_vals['tax_ids'] = tax_ids

        move_vals = {
            'move_type': 'out_refund',
            'partner_id': contract.partner_id.id,
            'company_id': contract.company_id.id,
            'currency_id': contract.currency_id.id,
            'journal_id': journal.id,
            'invoice_date': invoice_date or period_end or fields.Date.context_today(self),
            'ref': ref_str,
            'contract_id': contract.id,
            'contract_line_id': self.id,
            'contract_period_start': period_start,
            'contract_period_end': period_end,
            'invoice_line_ids': [Command.create(line_vals)],
        }
        return self.env['account.move'].create(move_vals)
