from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import formatLang


class CustomerPaymentRegisterContractLine(models.TransientModel):
    _name = 'customer.payment.register.contract.line'
    _description = 'سطر خصم العقد في تسجيل الدفعة'
    _inherit = ['analytic.mixin']
    _check_company_auto = True

    wizard_id = fields.Many2one(
        comodel_name='account.payment.register',
        required=True,
        ondelete='cascade',
    )
    company_id = fields.Many2one(related='wizard_id.company_id', readonly=True)
    currency_id = fields.Many2one(related='wizard_id.currency_id', readonly=True)

    apply = fields.Boolean(string='تطبيق', default=False)
    contract_line_id = fields.Many2one(
        comodel_name='customer.contract.line',
        string='سطر العقد',
        required=True,
        ondelete='cascade',
    )
    term_id = fields.Many2one(
        related='contract_line_id.term_id',
        string='البند',
        readonly=True,
    )
    value_type = fields.Selection(
        related='contract_line_id.value_type',
        string='النوع',
        readonly=True,
    )
    rate = fields.Float(string='النسبة %', digits='Discount')
    fixed_amount = fields.Monetary(string='القيمة الثابتة', currency_field='currency_id')
    base_amount = fields.Monetary(string='الأساس', currency_field='currency_id')
    amount = fields.Monetary(
        string='قيمة الخصم',
        currency_field='currency_id',
        compute='_compute_amount',
        store=True,
        readonly=False,
    )
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='الحساب المحاسبي',
        check_company=True,
        domain="[('account_type', '!=', 'off_balance')]",
    )
    already_applied = fields.Monetary(
        related='contract_line_id.applied_amount',
        string='المطبق سابقاً',
        currency_field='currency_id',
        readonly=True,
    )
    over_limit_warning = fields.Boolean(
        string='تجاوز القيمة',
        compute='_compute_over_limit_warning',
    )

    @api.depends('value_type', 'rate', 'fixed_amount', 'base_amount', 'currency_id')
    def _compute_amount(self):
        for line in self:
            curr = line.currency_id or line.company_id.currency_id
            if line.value_type == 'percentage':
                raw = (line.base_amount or 0.0) * ((line.rate or 0.0) / 100.0)
            else:
                raw = line.fixed_amount or 0.0
            line.amount = curr.round(raw) if curr else raw

    @api.depends('apply', 'value_type', 'fixed_amount', 'already_applied', 'amount')
    def _compute_over_limit_warning(self):
        for line in self:
            line.over_limit_warning = bool(
                line.apply
                and line.value_type == 'fixed'
                and line.fixed_amount > 0
                and (line.already_applied + line.amount) > line.fixed_amount + 1e-6
            )


class AccountPaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'

    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد',
        compute='_compute_contract_id',
        store=True,
        readonly=False,
        check_company=True,
    )
    available_contract_ids = fields.Many2many(
        comodel_name='customer.contract',
        string='العقود المتاحة',
        compute='_compute_available_contract_ids',
    )
    contract_discount_line_ids = fields.One2many(
        comodel_name='customer.payment.register.contract.line',
        inverse_name='wizard_id',
        string='خصومات العقد',
        compute='_compute_contract_discount_line_ids',
        store=True,
        readonly=False,
    )
    contract_base_amount = fields.Monetary(
        string='إجمالي الفواتير (الأساس)',
        currency_field='currency_id',
        compute='_compute_contract_amounts',
    )
    contract_discount_total = fields.Monetary(
        string='إجمالي خصومات العقد المختارة',
        currency_field='currency_id',
        compute='_compute_contract_amounts',
    )
    contract_covers_difference = fields.Boolean(
        string='الفرق مغطى بخصومات العقد',
        compute='_compute_contract_covers_difference',
    )
    contract_has_over_limit = fields.Boolean(
        string='تحذير تجاوز القيمة',
        compute='_compute_contract_amounts',
    )

    @api.depends('partner_id', 'company_id', 'payment_type')
    def _compute_available_contract_ids(self):
        Contract = self.env['customer.contract']
        for wizard in self:
            if wizard.partner_id and wizard.payment_type == 'inbound':
                partner_ids = list({wizard.partner_id.commercial_partner_id.id, wizard.partner_id.id})
                wizard.available_contract_ids = Contract.search([
                    ('partner_id', 'in', partner_ids),
                    ('company_id', '=', wizard.company_id.id),
                    ('state', '=', 'running'),
                ], order='date_start desc, id desc')
            else:
                wizard.available_contract_ids = Contract

    @api.depends('partner_id', 'company_id', 'payment_date', 'line_ids', 'payment_type')
    def _compute_contract_id(self):
        Contract = self.env['customer.contract']
        for wizard in self:
            if not wizard.partner_id or wizard.payment_type != 'inbound':
                wizard.contract_id = False
                continue
            move_contracts = wizard.line_ids.move_id.contract_id.filtered(lambda c: c.state == 'running')
            if len(move_contracts) == 1:
                wizard.contract_id = move_contracts
                continue
            branches = wizard.line_ids.move_id.partner_shipping_id
            branch = branches[:1] if len(branches) == 1 else False
            wizard.contract_id = Contract._find_running_contract(
                partner=wizard.partner_id,
                company=wizard.company_id,
                target_date=wizard.payment_date or fields.Date.context_today(wizard),
                branch=branch,
            )

    @api.depends('can_edit_wizard', 'contract_id')
    def _compute_group_payment(self):
        super()._compute_group_payment()
        for wizard in self:
            if wizard.can_edit_wizard and wizard.contract_id:
                wizard.group_payment = True

    @api.depends('contract_id', 'payment_date', 'source_amount', 'source_amount_currency', 'currency_id', 'source_currency_id', 'company_id')
    def _compute_contract_discount_line_ids(self):
        for wizard in self:
            if not wizard.contract_id or not wizard.can_edit_wizard or wizard.payment_type != 'inbound':
                wizard.contract_discount_line_ids = [Command.clear()]
                continue
            pay_date = wizard.payment_date or fields.Date.context_today(wizard)
            eligible = wizard.contract_id._get_collection_discount_lines(pay_date)
            base_amt = wizard._get_contract_base_amount()
            wht_account = wizard.company_id.contract_wht_account_id
            cmds = [Command.clear()]
            for cline in eligible:
                account = cline._get_effective_account()
                if not account and cline.application_method == 'withholding_tax' and wht_account:
                    account = wht_account
                cmds.append(Command.create({
                    'apply': False,
                    'contract_line_id': cline.id,
                    'rate': cline.rate,
                    'fixed_amount': cline.fixed_amount,
                    'base_amount': base_amt if cline.value_type == 'percentage' else 0.0,
                    'account_id': account.id if account else False,
                    'analytic_distribution': cline.analytic_distribution or wizard.contract_id.analytic_distribution,
                }))
            wizard.contract_discount_line_ids = cmds

    def _get_contract_base_amount(self):
        self.ensure_one()
        if not self.line_ids:
            return 0.0
        target_curr = self.currency_id or self.company_currency_id
        if self.source_currency_id == target_curr:
            return abs(self.source_amount_currency)
        if self.company_currency_id == target_curr:
            return abs(self.source_amount)
        if self.source_currency_id and target_curr:
            return self.source_currency_id._convert(
                abs(self.source_amount_currency),
                target_curr,
                self.company_id,
                self.payment_date or fields.Date.context_today(self),
            )
        return abs(self.source_amount)

    @api.depends(
        'contract_discount_line_ids.apply',
        'contract_discount_line_ids.amount',
        'contract_discount_line_ids.over_limit_warning',
        'source_amount',
        'source_amount_currency',
        'currency_id',
    )
    def _compute_contract_amounts(self):
        for wizard in self:
            wizard.contract_base_amount = wizard._get_contract_base_amount() if wizard.contract_id else 0.0
            selected = wizard.contract_discount_line_ids.filtered('apply')
            wizard.contract_discount_total = sum(selected.mapped('amount'))
            wizard.contract_has_over_limit = any(selected.mapped('over_limit_warning'))

    @api.depends('payment_difference', 'contract_discount_total', 'currency_id', 'contract_discount_line_ids.apply')
    def _compute_contract_covers_difference(self):
        for wizard in self:
            selected = wizard.contract_discount_line_ids.filtered('apply')
            curr = wizard.currency_id or wizard.company_currency_id
            wizard.contract_covers_difference = bool(
                selected
                and curr
                and curr.is_zero(wizard.payment_difference - wizard.contract_discount_total)
            )

    @api.onchange('amount')
    def _onchange_amount(self):
        if self.can_edit_wizard and self.currency_id and self.contract_discount_total:
            total_amount_values = self._get_total_amounts_to_pay(self._get_batches())
            expected_with_contract = max(
                0.0,
                total_amount_values['amount_by_default'] - self.unreconciled_paid_amount - self.contract_discount_total,
            )
            if self.currency_id.is_zero(self.amount - expected_with_contract):
                self.custom_user_amount = None
                self.custom_user_currency_id = None
                return
        super()._onchange_amount()

    @api.depends(
        'can_edit_wizard', 'source_amount', 'source_amount_currency', 'source_currency_id',
        'company_id', 'currency_id', 'payment_date', 'installments_mode', 'unreconciled_paid_amount',
        'contract_discount_line_ids.apply', 'contract_discount_line_ids.amount',
    )
    def _compute_amount(self):
        super()._compute_amount()
        for wizard in self:
            if (
                wizard.can_edit_wizard
                and wizard.journal_id
                and wizard.currency_id
                and wizard.payment_date
                and not wizard.custom_user_amount
                and wizard.contract_discount_total
            ):
                total_amount_values = wizard._get_total_amounts_to_pay(wizard._get_batches())
                base_due = max(0.0, total_amount_values['amount_by_default'] - wizard.unreconciled_paid_amount)
                wizard.amount = max(0.0, base_due - wizard.contract_discount_total)

    @api.depends('early_payment_discount_mode', 'contract_discount_line_ids.apply', 'contract_discount_line_ids.amount')
    def _compute_payment_difference_handling(self):
        super()._compute_payment_difference_handling()
        for wizard in self:
            if wizard.can_edit_wizard and wizard.contract_discount_total > 0:
                wizard.payment_difference_handling = 'reconcile'

    def _compute_show_payment_difference(self):
        super()._compute_show_payment_difference()
        for wizard in self:
            if (
                wizard.contract_discount_total > 0
                and wizard.payment_difference != 0.0
                and wizard.can_edit_wizard
                and (not wizard.can_group_payments or wizard.group_payment)
            ):
                wizard.show_payment_difference = True

    def _init_payments(self, to_process, edit_mode=False):
        if self.contract_discount_line_ids.filtered('apply'):
            return super(
                AccountPaymentRegister,
                self.with_context(force_payment_move=True),
            )._init_payments(to_process, edit_mode=edit_mode)
        return super()._init_payments(to_process, edit_mode=edit_mode)

    def _create_payment_vals_from_wizard(self, batch_result):
        selected = self.contract_discount_line_ids.filtered('apply')
        if not selected or self.payment_difference_handling != 'reconcile':
            vals = super()._create_payment_vals_from_wizard(batch_result)
            if self.contract_id:
                vals['contract_id'] = self.contract_id.id
            return vals

        used_lines = selected.mapped('contract_line_id').filtered(lambda l: l.state == 'used')
        if used_lines:
            raise UserError(self.env._(
                "لا يمكن استخدام بند العقد (%s) لأنه تم استخدامه مسبقاً.",
                ', '.join(used_lines.mapped('term_id.name')),
            ))

        payment_vals = {
            'date': self.payment_date,
            'amount': self.amount,
            'payment_type': self.payment_type,
            'partner_type': self.partner_type,
            'memo': self.communication,
            'journal_id': self.journal_id.id,
            'company_id': self.company_id.id,
            'currency_id': self.currency_id.id,
            'partner_id': self._get_payment_display_partner(self.line_ids, self.partner_id.id),
            'partner_bank_id': self.partner_bank_id.id,
            'payment_method_line_id': self.payment_method_line_id.id,
            'destination_account_id': self.line_ids[0].account_id.id,
            'write_off_line_vals': [],
            'contract_id': self.contract_id.id,
        }

        sign = 1 if self.payment_type == 'inbound' else -1
        total_contract_disc = sum(selected.mapped('amount'))

        if total_contract_disc > self.payment_difference + (self.currency_id.rounding if self.currency_id else 0.01):
            raise UserError(self.env._(
                "إجمالي خصومات العقد المختارة (%(disc)s) أكبر من فرق الدفعة (%(diff)s).",
                disc=formatLang(self.env, total_contract_disc, currency_obj=self.currency_id),
                diff=formatLang(self.env, self.payment_difference, currency_obj=self.currency_id),
            ))

        for line in selected:
            account = line.account_id or self.writeoff_account_id
            if not account:
                raise UserError(self.env._("يرجى تحديد الحساب المحاسبي للبند %s.", line.term_id.name))
            amt_curr = sign * line.amount
            bal = self.currency_id._convert(amt_curr, self.company_id.currency_id, self.company_id, self.payment_date)
            payment_vals['write_off_line_vals'].append({
                'name': f"{self.contract_id.name} · {line.term_id.name}",
                'account_id': account.id,
                'partner_id': self.partner_id.commercial_partner_id.id,
                'currency_id': self.currency_id.id,
                'amount_currency': amt_curr,
                'balance': bal,
                'analytic_distribution': line.analytic_distribution or self.contract_id.analytic_distribution,
                'contract_id': self.contract_id.id,
                'contract_line_id': line.contract_line_id.id,
            })

        remaining_diff = self.payment_difference - total_contract_disc
        if not self.currency_id.is_zero(remaining_diff):
            if not self.writeoff_account_id:
                raise UserError(self.env._("يرجى تحديد حساب فرق التسوية للرصيد المتبقي (%s).", remaining_diff))
            rem_curr = sign * remaining_diff
            payment_vals['write_off_line_vals'].append({
                'name': self.writeoff_label,
                'account_id': self.writeoff_account_id.id,
                'partner_id': self.partner_id.commercial_partner_id.id,
                'currency_id': self.currency_id.id,
                'amount_currency': rem_curr,
                'balance': self.currency_id._convert(rem_curr, self.company_id.currency_id, self.company_id, self.payment_date),
                'contract_id': self.contract_id.id,
            })

        return payment_vals
