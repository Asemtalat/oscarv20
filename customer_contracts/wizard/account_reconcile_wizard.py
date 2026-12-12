from markupsafe import Markup, escape

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import formatLang


class CustomerReconcileContractLine(models.TransientModel):
    _name = 'customer.reconcile.contract.line'
    _description = 'سطر بند العقد في شاشة التسوية'
    _inherit = ['analytic.mixin']
    _check_company_auto = True

    wizard_id = fields.Many2one(
        comodel_name='account.reconcile.wizard',
        required=True,
        ondelete='cascade',
    )
    company_id = fields.Many2one(related='wizard_id.company_id', readonly=True)
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        compute='_compute_currency_id',
    )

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
    value_display = fields.Char(string='القيمة', compute='_compute_value_display')
    base_amount = fields.Monetary(string='الأساس', currency_field='currency_id')
    amount = fields.Monetary(
        string='المبلغ',
        currency_field='currency_id',
        compute='_compute_amount',
        store=True,
        readonly=False,
    )
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='الحساب',
        check_company=True,
        domain="[('account_type', '!=', 'off_balance')]",
    )
    tax_id = fields.Many2one(
        comodel_name='account.tax',
        string='الضريبة',
        check_company=True,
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

    @api.depends('wizard_id.reco_currency_id', 'wizard_id.company_currency_id', 'wizard_id.move_line_ids')
    def _compute_currency_id(self):
        for line in self:
            wiz = line.wizard_id
            if wiz and wiz.move_line_ids:
                line.currency_id = wiz.reco_currency_id or wiz.company_currency_id
            elif wiz:
                line.currency_id = wiz.company_currency_id or self.env.company.currency_id
            else:
                line.currency_id = self.env.company.currency_id

    @api.depends('value_type', 'rate', 'fixed_amount', 'currency_id')
    def _compute_value_display(self):
        for line in self:
            if line.value_type == 'percentage':
                rate_str = f"{line.rate:g}"
                line.value_display = f"{rate_str}%"
            else:
                line.value_display = formatLang(
                    self.env, line.fixed_amount, currency_obj=line.currency_id or line.company_id.currency_id
                )

    @api.depends('value_type', 'rate', 'fixed_amount', 'base_amount', 'currency_id')
    def _compute_amount(self):
        for line in self:
            currency = line.currency_id or line.company_id.currency_id
            if line.value_type == 'percentage':
                raw = (line.base_amount or 0.0) * ((line.rate or 0.0) / 100.0)
            else:
                raw = line.fixed_amount or 0.0
            line.amount = currency.round(raw) if currency else raw

    @api.depends('apply', 'value_type', 'fixed_amount', 'already_applied', 'amount')
    def _compute_over_limit_warning(self):
        for line in self:
            line.over_limit_warning = bool(
                line.apply
                and line.value_type == 'fixed'
                and line.fixed_amount > 0
                and (line.already_applied + line.amount) > line.fixed_amount + 1e-6
            )


class AccountReconcileWizard(models.TransientModel):
    _inherit = 'account.reconcile.wizard'

    contract_partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='العميل',
        compute='_compute_contract_context',
    )
    available_contract_ids = fields.Many2many(
        comodel_name='customer.contract',
        string='العقود المتاحة',
        compute='_compute_contract_context',
    )
    has_active_contract = fields.Boolean(
        string='يوجد عقد ساري',
        compute='_compute_contract_context',
    )
    contract_terms_badge = fields.Selection(
        selection=[('contract_terms', 'Contract Terms')],
        string='بنود العقد',
    )
    use_contract_terms = fields.Boolean(
        string='تطبيق بنود العقد',
        compute='_compute_use_contract_terms',
    )
    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد',
        check_company=True,
        domain="[('id', 'in', available_contract_ids)]",
    )
    contract_base_invoice_label = fields.Char(
        string='الفواتير المرجعية',
        compute='_compute_contract_base_info',
    )
    contract_base_amount = fields.Monetary(
        string='إجمالي الفواتير (الأساس)',
        currency_field='reco_currency_id',
        compute='_compute_contract_base_amount',
    )
    contract_term_line_ids = fields.One2many(
        comodel_name='customer.reconcile.contract.line',
        inverse_name='wizard_id',
        string='بنود العقد عند التحصيل',
    )
    contract_difference_amount = fields.Monetary(
        string='فرق السداد',
        currency_field='reco_currency_id',
        compute='_compute_contract_summary',
    )
    contract_covered_amount = fields.Monetary(
        string='المغطى من بنود العقد',
        currency_field='reco_currency_id',
        compute='_compute_contract_summary',
    )
    contract_remaining_amount = fields.Monetary(
        string='المتبقي',
        currency_field='reco_currency_id',
        compute='_compute_contract_summary',
    )
    contract_fully_covered = fields.Boolean(
        string='مغطى بالكامل من العقد',
        compute='_compute_contract_summary',
    )
    contract_has_over_limit = fields.Boolean(
        string='تحذير تجاوز القيمة',
        compute='_compute_contract_summary',
    )
    contract_out_of_period_warning = fields.Boolean(
        string='خارج فترة العقد',
        compute='_compute_contract_summary',
    )
    contract_no_collection_lines = fields.Boolean(
        string='لا توجد بنود تحصيل',
        compute='_compute_contract_summary',
    )
    contract_account_note = fields.Char(
        string='الحساب',
        default='من بنود العقد (حساب لكل بند)',
        readonly=True,
    )
    contract_analytic_note = fields.Char(
        string='التحليلي',
        default='من بنود العقد',
        readonly=True,
    )
    contract_entry_preview_html = fields.Html(
        string='معاينة القيد اللي هيتعمل',
        compute='_compute_contract_entry_preview_html',
        sanitize=False,
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if 'move_line_ids' in res and res['move_line_ids']:
            aml_ids = self.env.context.get('active_ids', [])
            amls = self.env['account.move.line'].browse(aml_ids)
            partners = amls.partner_id.commercial_partner_id
            if len(partners) == 1 and amls:
                company = amls[0].company_id
                check_date = max(aml.date for aml in amls)
                debit_lines = amls.filtered(lambda l: l.balance > 0 or l.amount_currency > 0)
                branches = debit_lines.move_id.partner_shipping_id
                branch = branches[:1] if len(branches) == 1 else False
                Contract = self.env['customer.contract']
                move_contracts = amls.move_id.contract_id.filtered(
                    lambda c: c.state == 'running' and c.company_id == company
                )
                if len(move_contracts) == 1:
                    contract = move_contracts
                else:
                    contract = Contract._find_running_contract(
                        partner=amls.partner_id[:1] if len(amls.partner_id) == 1 else partners,
                        company=company,
                        target_date=check_date,
                        branch=branch,
                    )
                if contract:
                    res['contract_id'] = contract.id
                    foreign_currs = amls.currency_id - company.currency_id
                    reco_curr = foreign_currs if len(foreign_currs) == 1 else company.currency_id
                    base_amt = self._compute_debit_base_from_amls(amls, reco_curr)
                    eligible_lines = self._get_eligible_contract_lines(contract, check_date)
                    if eligible_lines:
                        res['contract_terms_badge'] = 'contract_terms'
                        res['contract_term_line_ids'] = self._build_contract_term_line_commands(
                            contract, eligible_lines, base_amt
                        )
                        inv_names = ', '.join(debit_lines.move_id.mapped('name'))
                        res['label'] = (
                            f"{contract.name} — {inv_names} خصومات عقد"
                            if inv_names else f"{contract.name} خصومات عقد"
                        )
        return res

    @api.model
    def _get_eligible_contract_lines(self, contract, check_date):
        return contract._get_collection_discount_lines(check_date)

    @api.model
    def _compute_debit_base_from_amls(self, amls, target_currency):
        debit_lines = amls.filtered(lambda l: l.balance > 0 or l.amount_currency > 0)
        if not debit_lines:
            return 0.0
        total = 0.0
        for line in debit_lines:
            residual = abs(line.amount_residual) if line.amount_residual else abs(line.debit)
            if line.currency_id == target_currency and line.amount_residual_currency:
                total += abs(line.amount_residual_currency)
            elif line.company_currency_id == target_currency:
                total += residual
            elif target_currency:
                total += line.company_currency_id._convert(
                    residual, target_currency, line.company_id, line.date
                )
            else:
                total += residual
        return target_currency.round(total) if target_currency else total

    @api.model
    def _build_contract_term_line_commands(self, contract, contract_lines, base_amount):
        commands = []
        wht_account = contract.company_id.contract_wht_account_id
        for cline in contract_lines:
            account = cline._get_effective_account()
            if not account and cline.application_method == 'withholding_tax' and wht_account:
                account = wht_account
            tax = cline._get_effective_vat_tax(contract.company_id) if cline.subject_to_vat_14 else False
            commands.append(Command.create({
                'apply': False,
                'contract_line_id': cline.id,
                'rate': cline.rate,
                'fixed_amount': cline.fixed_amount,
                'base_amount': base_amount if cline.value_type == 'percentage' else 0.0,
                'account_id': account.id if account else False,
                'analytic_distribution': cline.analytic_distribution or contract.analytic_distribution,
                'tax_id': tax.id if tax else False,
            }))
        return commands

    @api.depends('contract_terms_badge')
    def _compute_use_contract_terms(self):
        for wizard in self:
            wizard.use_contract_terms = wizard.contract_terms_badge == 'contract_terms'

    @api.depends('move_line_ids.partner_id', 'company_id', 'date')
    def _compute_contract_context(self):
        Contract = self.env['customer.contract']
        for wizard in self:
            partners = wizard.move_line_ids.partner_id.commercial_partner_id
            if len(partners) == 1:
                partner = partners
                wizard.contract_partner_id = partner
                partner_ids = list({partner.id, *wizard.move_line_ids.partner_id.ids})
                contracts = Contract.search([
                    ('partner_id', 'in', partner_ids),
                    ('company_id', '=', wizard.company_id.id),
                    ('state', '=', 'running'),
                ], order='date_start desc, id desc')
                wizard.available_contract_ids = contracts
                wizard.has_active_contract = bool(contracts)
            else:
                wizard.contract_partner_id = False
                wizard.available_contract_ids = Contract
                wizard.has_active_contract = False

    @api.depends('move_line_ids', 'reco_currency_id', 'company_currency_id')
    def _compute_contract_base_amount(self):
        for wizard in self:
            target_curr = wizard.reco_currency_id or wizard.company_currency_id
            wizard.contract_base_amount = wizard._compute_debit_base_from_amls(
                wizard.move_line_ids._origin or wizard.move_line_ids,
                target_curr,
            )

    @api.depends('move_line_ids', 'contract_base_amount', 'reco_currency_id', 'company_currency_id')
    def _compute_contract_base_info(self):
        for wizard in self:
            amls = wizard.move_line_ids._origin or wizard.move_line_ids
            debit_lines = amls.filtered(lambda l: l.balance > 0 or l.amount_currency > 0)
            moves = debit_lines.move_id
            curr = wizard.reco_currency_id or wizard.company_currency_id
            formatted = formatLang(self.env, wizard.contract_base_amount, currency_obj=curr)
            if len(moves) == 1:
                wizard.contract_base_invoice_label = f"{moves.name} · {formatted}"
            elif len(moves) > 1:
                names = ', '.join(moves.mapped('name')[:3])
                suffix = '...' if len(moves) > 3 else ''
                wizard.contract_base_invoice_label = f"{len(moves)} فواتير ({names}{suffix}) · {formatted}"
            else:
                wizard.contract_base_invoice_label = formatted

    @api.depends(
        'use_contract_terms',
        'contract_id',
        'contract_id.date_start',
        'contract_id.date_end',
        'date',
        'amount_currency',
        'edit_mode',
        'edit_mode_amount_currency',
        'contract_term_line_ids',
        'contract_term_line_ids.apply',
        'contract_term_line_ids.amount',
        'contract_term_line_ids.over_limit_warning',
        'reco_currency_id',
        'company_currency_id',
    )
    def _compute_contract_summary(self):
        for wizard in self:
            curr = wizard.reco_currency_id or wizard.company_currency_id
            diff = abs(wizard.edit_mode_amount_currency if wizard.edit_mode else wizard.amount_currency)
            selected = wizard.contract_term_line_ids.filtered('apply') if wizard.use_contract_terms else wizard.contract_term_line_ids.browse()
            covered = sum(selected.mapped('amount'))
            wizard.contract_difference_amount = diff
            wizard.contract_covered_amount = covered
            wizard.contract_remaining_amount = diff - covered
            wizard.contract_fully_covered = bool(
                wizard.use_contract_terms
                and selected
                and curr
                and curr.is_zero(diff - covered)
            )
            wizard.contract_has_over_limit = any(selected.mapped('over_limit_warning'))
            check_date = wizard.date or fields.Date.context_today(wizard)
            wizard.contract_out_of_period_warning = bool(
                wizard.use_contract_terms
                and wizard.contract_id
                and (
                    (wizard.contract_id.date_start and check_date < wizard.contract_id.date_start)
                    or (wizard.contract_id.date_end and check_date > wizard.contract_id.date_end)
                )
            )
            wizard.contract_no_collection_lines = bool(
                wizard.use_contract_terms
                and wizard.contract_id
                and not wizard.contract_term_line_ids
            )

    @api.depends(
        'use_contract_terms',
        'contract_id',
        'contract_term_line_ids.apply',
        'contract_term_line_ids.account_id',
        'contract_term_line_ids.amount',
        'contract_term_line_ids.contract_line_id',
        'reco_account_id',
        'account_id',
        'amount_currency',
        'edit_mode',
        'edit_mode_amount_currency',
        'contract_partner_id',
        'to_partner_id',
        'label',
    )
    def _compute_contract_entry_preview_html(self):
        for wizard in self:
            if not wizard.use_contract_terms:
                wizard.contract_entry_preview_html = False
                continue
            selected = wizard.contract_term_line_ids.filtered('apply')
            if not selected:
                wizard.contract_entry_preview_html = Markup(
                    '<div class="text-muted small fst-italic p-2">%s</div>'
                ) % self.env._('اختر بنداً واحداً أو أكثر من بنود العقد لمعاينة القيد المحاسبي.')
                continue

            curr = wizard.reco_currency_id or wizard.company_currency_id
            amount_curr = wizard.edit_mode_amount_currency if wizard.edit_mode else wizard.amount_currency
            sign = 1 if amount_curr >= 0 else -1
            partner_name = (wizard.to_partner_id or wizard.contract_partner_id).display_name or ''
            rows_html = []
            total_debit = 0.0
            total_credit = 0.0

            for line in selected:
                signed_amt = sign * (line.amount or 0.0)
                debit = signed_amt if signed_amt > 0 else 0.0
                credit = -signed_amt if signed_amt < 0 else 0.0
                total_debit += debit
                total_credit += credit
                acc_name = line.account_id.display_name or wizard.account_id.display_name or self.env._('غير محدد')
                cline_name = line.contract_line_id.display_name or line.term_id.name or ''
                rows_html.append(
                    Markup(
                        '<tr>'
                        '<td>%s</td>'
                        '<td>%s</td>'
                        '<td>%s</td>'
                        '<td class="text-end">%s</td>'
                        '<td class="text-end">%s</td>'
                        '</tr>'
                    ) % (
                        acc_name,
                        partner_name,
                        cline_name,
                        formatLang(self.env, debit, currency_obj=curr) if debit else '',
                        formatLang(self.env, credit, currency_obj=curr) if credit else '',
                    )
                )

            remaining = wizard.contract_remaining_amount
            if curr and not curr.is_zero(remaining) and wizard.account_id:
                rem_signed = sign * remaining
                debit = rem_signed if rem_signed > 0 else 0.0
                credit = -rem_signed if rem_signed < 0 else 0.0
                total_debit += debit
                total_credit += credit
                rows_html.append(
                    Markup(
                        '<tr class="table-warning">'
                        '<td>%s</td>'
                        '<td>%s</td>'
                        '<td>%s</td>'
                        '<td class="text-end">%s</td>'
                        '<td class="text-end">%s</td>'
                        '</tr>'
                    ) % (
                        wizard.account_id.display_name,
                        partner_name,
                        wizard.label or self.env._('المتبقي'),
                        formatLang(self.env, debit, currency_obj=curr) if debit else '',
                        formatLang(self.env, credit, currency_obj=curr) if credit else '',
                    )
                )

            reco_signed = -(sign * (wizard.contract_covered_amount + (remaining if wizard.account_id else 0.0)))
            reco_debit = reco_signed if reco_signed > 0 else 0.0
            reco_credit = -reco_signed if reco_signed < 0 else 0.0
            total_debit += reco_debit
            total_credit += reco_credit
            rows_html.append(
                Markup(
                    '<tr class="fw-semibold">'
                    '<td>%s</td>'
                    '<td>%s</td>'
                    '<td></td>'
                    '<td class="text-end">%s</td>'
                    '<td class="text-end">%s</td>'
                    '</tr>'
                ) % (
                    wizard.reco_account_id.display_name or '',
                    wizard.contract_partner_id.display_name or partner_name,
                    formatLang(self.env, reco_debit, currency_obj=curr) if reco_debit else '',
                    formatLang(self.env, reco_credit, currency_obj=curr) if reco_credit else '',
                )
            )

            wizard.contract_entry_preview_html = Markup(
                '<table class="table table-sm table-hover mb-0">'
                '<thead><tr>'
                '<th>%s</th><th>%s</th><th>%s</th>'
                '<th class="text-end">%s</th><th class="text-end">%s</th>'
                '</tr></thead>'
                '<tbody>%s</tbody>'
                '<tfoot><tr class="fw-bold table-active">'
                '<td colspan="3">%s</td>'
                '<td class="text-end">%s</td>'
                '<td class="text-end">%s</td>'
                '</tr></tfoot>'
                '</table>'
            ) % (
                self.env._('الحساب'),
                self.env._('الطرف'),
                self.env._('سطر العقد'),
                self.env._('مدين'),
                self.env._('دائن'),
                Markup('').join(rows_html),
                self.env._('الإجمالي'),
                formatLang(self.env, total_debit, currency_obj=curr),
                formatLang(self.env, total_credit, currency_obj=curr),
            )

    @api.onchange('reco_model_id')
    def _onchange_reco_model_id(self):
        super()._onchange_reco_model_id()
        if self.reco_model_id:
            self.contract_terms_badge = False

    @api.onchange('contract_terms_badge')
    def _onchange_contract_terms_badge(self):
        if self.contract_terms_badge == 'contract_terms':
            self.reco_model_id = False
            if not self.contract_id and self.available_contract_ids:
                self.contract_id = self.available_contract_ids[:1]
            if self.contract_id and not self.contract_term_line_ids:
                self._reload_contract_term_lines()

    @api.onchange('contract_id', 'date', 'contract_base_amount')
    def _onchange_contract_reload_lines(self):
        if self.contract_id:
            self._reload_contract_term_lines()
        else:
            self.contract_term_line_ids = [Command.clear()]

    @api.onchange('contract_term_line_ids')
    def _onchange_contract_term_lines_edit_mode(self):
        if self.edit_mode and self.use_contract_terms:
            selected = self.contract_term_line_ids.filtered('apply')
            if selected:
                sign = 1 if self.amount_currency >= 0 else -1
                self.edit_mode_amount_currency = sign * sum(selected.mapped('amount'))

    def reconcile(self):
        self.ensure_one()
        selected = self.contract_term_line_ids.filtered('apply') if self.use_contract_terms else self.contract_term_line_ids.browse()
        if selected and self.allow_partials and not self.edit_mode:
            # Partial reconciliation WITH contract discounts:
            # Create a posted write-off entry ONLY for the selected discount total,
            # then partially reconcile it with the invoice/payment lines so the
            # uncovered remainder stays open on the invoice.
            wizard = self.with_context(
                no_exchange_difference=not all(self.move_line_ids.account_id.mapped('reconcile')),
                contract_partial_write_off=True,
            )
            move_lines_to_reconcile = wizard.move_line_ids._origin
            do_transfer = wizard.is_transfer_required
            transfer_move = None
            if do_transfer:
                transfer_move = wizard.create_transfer()
                lines_to_transfer = move_lines_to_reconcile.filtered(
                    lambda line: line.account_id == wizard.transfer_from_account_id
                )
                transfer_line_from = transfer_move.line_ids.filtered(
                    lambda line: line.account_id == wizard.transfer_from_account_id
                )
                transfer_line_to = transfer_move.line_ids.filtered(
                    lambda line: line.account_id == wizard.reco_account_id
                )
                (lines_to_transfer + transfer_line_from).reconcile()
                move_lines_to_reconcile = move_lines_to_reconcile - lines_to_transfer + transfer_line_to

            write_off_move = wizard.create_write_off()
            write_off_line_to_reconcile = write_off_move.line_ids[0]
            move_lines_to_reconcile += write_off_line_to_reconcile
            self.env['account.move.line']._reconcile_plan([[move_lines_to_reconcile, write_off_line_to_reconcile]])

            contract_lines = selected.mapped('contract_line_id')
            if contract_lines:
                contract_lines.invalidate_recordset(['journal_line_ids', 'applied_amount', 'remaining_amount', 'state'])
                contract_lines._compute_applied_amounts()
                contract_lines._compute_usage_state()
            return move_lines_to_reconcile if not do_transfer else (move_lines_to_reconcile + transfer_move.line_ids)

        result = super().reconcile()
        if selected:
            contract_lines = selected.mapped('contract_line_id')
            if contract_lines:
                contract_lines.invalidate_recordset(['journal_line_ids', 'applied_amount', 'remaining_amount', 'state'])
                contract_lines._compute_applied_amounts()
                contract_lines._compute_usage_state()
        return result

    def _reload_contract_term_lines(self):
        self.ensure_one()
        if not self.contract_id:
            self.contract_term_line_ids = [Command.clear()]
            return
        check_date = self.date or fields.Date.context_today(self)
        eligible = self._get_eligible_contract_lines(self.contract_id, check_date)
        self.contract_term_line_ids = [Command.clear()] + self._build_contract_term_line_commands(
            self.contract_id, eligible, self.contract_base_amount
        )

    def _create_write_off_lines(self, partner=None):
        selected = self.contract_term_line_ids.filtered('apply') if self.use_contract_terms else self.contract_term_line_ids.browse()
        if not selected:
            return super()._create_write_off_lines(partner=partner)

        used_lines = selected.mapped('contract_line_id').filtered(lambda l: l.state == 'used')
        if used_lines:
            raise UserError(self.env._(
                "لا يمكن استخدام بند العقد (%s) لأنه تم استخدامه مسبقاً.",
                ', '.join(used_lines.mapped('term_id.name')),
            ))

        if not partner:
            partner = self.env['res.partner']
        to_partner = self.to_partner_id if self.is_rec_pay_account else partner
        amount_currency = self.edit_mode_amount_currency or self.amount_currency
        amount = self.edit_mode_amount or self.amount
        curr = self.reco_currency_id or self.company_currency_id
        comp_curr = self.company_currency_id

        sign = 1 if amount_currency >= 0 else -1
        total_covered_curr = sum(selected.mapped('amount'))
        abs_diff_curr = abs(amount_currency)
        is_partial_contract_wo = bool(
            self.env.context.get('contract_partial_write_off')
            or (self.allow_partials and not self.edit_mode)
        )

        if not self.edit_mode and total_covered_curr > abs_diff_curr + (curr.rounding if curr else 0.01):
            raise UserError(self.env._(
                "إجمالي الخصومات المختارة (%(covered)s) أكبر من فرق السداد (%(diff)s).",
                covered=formatLang(self.env, total_covered_curr, currency_obj=curr),
                diff=formatLang(self.env, abs_diff_curr, currency_obj=curr),
            ))

        remaining_curr = abs_diff_curr - total_covered_curr
        if not is_partial_contract_wo and curr and not curr.is_zero(remaining_curr) and not self.account_id:
            raise UserError(self.env._(
                "يوجد متبقي من فرق السداد (%s) لم يتم تغطيته ببنود العقد؛ يرجى تحديد حساب لفرق التسوية أو تغطية المبلغ بالكامل.",
                formatLang(self.env, remaining_curr, currency_obj=curr),
            ))

        rate = abs(amount / amount_currency) if amount_currency else 1.0
        if is_partial_contract_wo:
            wo_amount_currency = sign * total_covered_curr
            wo_amount = wo_amount_currency if curr == comp_curr else comp_curr.round(wo_amount_currency * rate)
            needs_remaining_line = False
        else:
            wo_amount_currency = amount_currency
            wo_amount = amount
            needs_remaining_line = bool(curr and not curr.is_zero(remaining_curr))

        # First line MUST be reco_account_id because AccountReconcileWizard.reconcile()
        # picks write_off_move.line_ids[0] for reconciliation.
        line_ids_commands = [
            Command.create({
                'name': self.label or self.env._('خصومات عقد %s', self.contract_id.name),
                'account_id': self.reco_account_id.id,
                'partner_id': partner.id,
                'currency_id': curr.id,
                'amount_currency': -wo_amount_currency,
                'balance': -wo_amount,
                'contract_id': self.contract_id.id,
            }),
        ]

        running_balance = 0.0

        for idx, wline in enumerate(selected):
            account = wline.account_id or self.account_id
            if not account:
                raise UserError(self.env._("يرجى تحديد الحساب المحاسبي للبند %s.", wline.term_id.name))
            line_amt_curr = sign * wline.amount
            is_last_without_rem = (idx == len(selected) - 1) and not needs_remaining_line
            if curr == comp_curr:
                line_balance = line_amt_curr
            elif is_last_without_rem:
                line_balance = wo_amount - running_balance
            else:
                line_balance = comp_curr.round(line_amt_curr * rate)
            running_balance += line_balance

            if wline.tax_id:
                tax_data = self._compute_contract_line_tax_data(
                    wline=wline,
                    account=account,
                    to_partner=to_partner,
                    curr=curr,
                    amount_currency=line_amt_curr,
                    amount=line_balance,
                )
                line_ids_commands.append(Command.create({
                    'name': f"{self.contract_id.name} · {wline.term_id.name}",
                    'account_id': account.id,
                    'partner_id': to_partner.id,
                    'currency_id': curr.id,
                    'analytic_distribution': wline.analytic_distribution or self.analytic_distribution,
                    'tax_ids': wline.tax_id.ids,
                    'tax_tag_ids': tax_data['base_tax_tag_ids'],
                    'amount_currency': tax_data['base_amount_currency'],
                    'balance': tax_data['base_amount'],
                    'contract_id': self.contract_id.id,
                    'contract_line_id': wline.contract_line_id.id,
                }))
                for tax_datum in tax_data['tax_lines_data']:
                    line_ids_commands.append(Command.create({
                        'name': wline.tax_id.name,
                        'account_id': tax_datum['tax_account_id'],
                        'partner_id': to_partner.id,
                        'currency_id': curr.id,
                        'tax_tag_ids': tax_datum['tax_tag_ids'],
                        'amount_currency': tax_datum['tax_amount_currency'],
                        'balance': tax_datum['tax_amount'],
                        'contract_id': self.contract_id.id,
                    }))
            else:
                line_ids_commands.append(Command.create({
                    'name': f"{self.contract_id.name} · {wline.term_id.name}",
                    'account_id': account.id,
                    'partner_id': to_partner.id,
                    'currency_id': curr.id,
                    'analytic_distribution': wline.analytic_distribution or self.analytic_distribution,
                    'amount_currency': line_amt_curr,
                    'balance': line_balance,
                    'contract_id': self.contract_id.id,
                    'contract_line_id': wline.contract_line_id.id,
                }))

        if needs_remaining_line:
            rem_amt_curr = sign * remaining_curr
            rem_balance = rem_amt_curr if curr == comp_curr else (amount - running_balance)
            line_ids_commands.append(Command.create({
                'name': self.label or self.env._('Write-Off'),
                'account_id': self.account_id.id,
                'partner_id': to_partner.id,
                'currency_id': curr.id,
                'analytic_distribution': self.analytic_distribution,
                'amount_currency': rem_amt_curr,
                'balance': rem_balance,
                'contract_id': self.contract_id.id,
            }))

        return line_ids_commands

    def _compute_contract_line_tax_data(self, wline, account, to_partner, curr, amount_currency, amount):
        AccountTax = self.env['account.tax']
        rate = abs(amount_currency / amount) if amount else 1.0
        tax_type = wline.tax_id.type_tax_use
        is_refund = (tax_type == 'sale' and amount_currency > 0.0) or (tax_type == 'purchase' and amount_currency < 0.0)
        base_line = AccountTax._prepare_base_line_for_taxes_computation(
            self,
            partner_id=to_partner,
            currency_id=curr,
            tax_ids=wline.tax_id,
            price_unit=amount_currency,
            quantity=1.0,
            account_id=account,
            is_refund=is_refund,
            rate=rate,
            special_mode='total_included',
        )
        base_lines = [base_line]
        AccountTax._add_tax_details_in_base_lines(base_lines, self.company_id)
        AccountTax._round_base_lines_tax_details(base_lines, self.company_id)
        AccountTax._add_accounting_data_in_base_lines_tax_details(base_lines, self.company_id, include_caba_tags=True)
        tax_results = AccountTax._prepare_tax_lines(base_lines, self.company_id)
        _base_line, base_to_update = tax_results['base_lines_to_update'][0]
        tax_lines_data = []
        for tax_line_vals in tax_results['tax_lines_to_add']:
            tax_lines_data.append({
                'tax_amount': tax_line_vals['balance'],
                'tax_amount_currency': tax_line_vals['amount_currency'],
                'tax_tag_ids': tax_line_vals['tax_tag_ids'],
                'tax_account_id': tax_line_vals['account_id'],
            })
        base_amount_currency = base_to_update['amount_currency']
        base_amount = amount - sum(entry['tax_amount'] for entry in tax_lines_data)
        return {
            'base_amount': base_amount,
            'base_amount_currency': base_amount_currency,
            'base_tax_tag_ids': base_to_update['tax_tag_ids'],
            'tax_lines_data': tax_lines_data,
        }
