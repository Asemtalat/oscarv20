from datetime import date

from odoo import Command, api, fields, models
from odoo.fields import Domain


class CustomerContractReportLine(models.TransientModel):
    _name = 'customer.contract.report.line'
    _description = 'سطر تقرير بنود العقد (متوقع مقابل فعلي)'

    wizard_id = fields.Many2one('customer.contract.report.wizard', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='wizard_id.currency_id', readonly=True)
    partner_id = fields.Many2one('res.partner', string='العميل', readonly=True)
    contract_id = fields.Many2one('customer.contract', string='العقد', readonly=True)
    contract_line_id = fields.Many2one('customer.contract.line', string='سطر العقد', readonly=True)
    term_id = fields.Many2one('customer.contract.term', string='البند', readonly=True)
    category_id = fields.Many2one(related='term_id.category_id', string='التصنيف', readonly=True)
    application_method = fields.Selection(related='contract_line_id.application_method', string='طريقة التطبيق', readonly=True)
    expected_amount = fields.Monetary(string='المتوقع حسب العقد', currency_field='currency_id', readonly=True)
    actual_amount = fields.Monetary(string='المسجل فعلاً', currency_field='currency_id', readonly=True)
    variance_amount = fields.Monetary(string='الفرق / المتبقي', currency_field='currency_id', readonly=True)


class CustomerContractReportInvoiceLine(models.TransientModel):
    _name = 'customer.contract.report.invoice.line'
    _description = 'سطر فواتير العميل والخصومات في التقرير'

    wizard_id = fields.Many2one('customer.contract.report.wizard', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='wizard_id.currency_id', readonly=True)
    partner_id = fields.Many2one('res.partner', string='العميل', readonly=True)
    contract_id = fields.Many2one('customer.contract', string='العقد', readonly=True)
    move_id = fields.Many2one('account.move', string='الفاتورة / الإشعار', readonly=True)
    invoice_date = fields.Date(string='التاريخ', readonly=True)
    move_type = fields.Selection(related='move_id.move_type', string='النوع', readonly=True)
    gross_amount = fields.Monetary(string='القيمة قبل خصم الفاتورة', currency_field='currency_id', readonly=True)
    invoice_discount_amount = fields.Monetary(string='خصم على سطور الفاتورة', currency_field='currency_id', readonly=True)
    net_invoiced_amount = fields.Monetary(string='صافي الفاتورة (قبل الضريبة)', currency_field='currency_id', readonly=True)
    collection_discount_amount = fields.Monetary(string='خصومات التحصيل والتسوية المرتبطة', currency_field='currency_id', readonly=True)
    discount_details = fields.Char(string='تفاصيل الخصومات', readonly=True)


class CustomerContractReportWizard(models.TransientModel):
    _name = 'customer.contract.report.wizard'
    _description = 'تقرير تحليل عقود العملاء وصافي الربحية'

    @api.model
    def _default_date_from(self):
        today = fields.Date.context_today(self)
        return date(today.year, 1, 1)

    company_id = fields.Many2one(
        'res.company',
        string='الشركة',
        required=True,
        default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(related='company_id.currency_id', readonly=True)
    date_from = fields.Date(string='من تاريخ', required=True, default=_default_date_from)
    date_to = fields.Date(string='إلى تاريخ', required=True, default=fields.Date.context_today)
    partner_id = fields.Many2one('res.partner', string='العميل', domain="[('parent_id', '=', False)]")
    contract_id = fields.Many2one(
        'customer.contract',
        string='العقد',
        domain="[('company_id', '=', company_id)]",
    )

    total_gross_sales = fields.Monetary(string='إجمالي المبيعات', currency_field='currency_id', readonly=True)
    total_returns = fields.Monetary(string='المرتجعات', currency_field='currency_id', readonly=True)
    total_net_sales = fields.Monetary(string='صافي المبيعات', currency_field='currency_id', readonly=True)
    total_invoice_discounts = fields.Monetary(string='خصومات سطور الفواتير', currency_field='currency_id', readonly=True)
    total_expected_terms = fields.Monetary(string='إجمالي البنود المتوقعة', currency_field='currency_id', readonly=True)
    total_actual_terms = fields.Monetary(string='إجمالي المسجل فعلاً (قيود/إشعارات)', currency_field='currency_id', readonly=True)
    net_realized_sales = fields.Monetary(string='الصافي بعد كل الخصومات', currency_field='currency_id', readonly=True)
    discount_pct_of_sales = fields.Float(string='نسبة الخصومات من المبيعات (%)', digits=(16, 2), readonly=True)

    summary_line_ids = fields.One2many('customer.contract.report.line', 'wizard_id', string='تفاصيل بنود العقود')
    invoice_line_ids = fields.One2many('customer.contract.report.invoice.line', 'wizard_id', string='تفاصيل الفواتير والخصومات')

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        if self.partner_id and self.contract_id and self.contract_id.partner_id != self.partner_id.commercial_partner_id:
            self.contract_id = False

    def _compute_report_data(self):
        self.ensure_one()
        Contract = self.env['customer.contract']
        AccountMove = self.env['account.move']
        AccountMoveLine = self.env['account.move.line']
        comp_curr = self.company_id.currency_id

        domain = [
            ('company_id', '=', self.company_id.id),
            ('date_start', '<=', self.date_to),
            ('date_end', '>=', self.date_from),
            ('state', 'in', ('running', 'expired')),
        ]
        if self.contract_id:
            domain = [('id', '=', self.contract_id.id)]
        elif self.partner_id:
            domain.append(('partner_id', '=', self.partner_id.commercial_partner_id.id))

        contracts = Contract.search(domain, order='partner_id, date_start')

        total_gross = 0.0
        total_returns = 0.0
        total_inv_disc = 0.0
        total_expected = 0.0
        total_actual = 0.0
        summary_cmds = [Command.clear()]
        invoice_cmds = [Command.clear()]

        processed_partners = set()
        for contract in contracts:
            eff_from = max(self.date_from, contract.date_start)
            eff_to = min(self.date_to, contract.date_end)
            metrics = contract._get_partner_sales_metrics(eff_from, eff_to)

            # Convert metrics from contract currency to company currency for consistent aggregation
            def to_comp(val):
                if contract.currency_id != comp_curr:
                    return contract.currency_id._convert(val, comp_curr, self.company_id, eff_to)
                return val

            c_gross = to_comp(metrics['gross_sales'])
            c_returns = to_comp(metrics['returns'])
            c_net_sales = to_comp(metrics['net_sales'])
            c_collected = to_comp(metrics['collected_amount'])

            if contract.partner_id.id not in processed_partners or self.contract_id:
                total_gross += c_gross
                total_returns += c_returns
                processed_partners.add(contract.partner_id.id)

            # Invoice breakdown lines
            for move in metrics['moves']:
                conv_date = move.invoice_date or move.date
                move_inv_disc = 0.0
                move_gross = 0.0
                for iline in move.invoice_line_ids.filtered(lambda l: l.display_type == 'product'):
                    gross_line_curr = iline.quantity * iline.price_unit
                    disc_line_curr = gross_line_curr * ((iline.discount or 0.0) / 100.0)
                    if move.currency_id != comp_curr:
                        gross_line = move.currency_id._convert(gross_line_curr, comp_curr, self.company_id, conv_date)
                        disc_line = move.currency_id._convert(disc_line_curr, comp_curr, self.company_id, conv_date)
                    else:
                        gross_line = gross_line_curr
                        disc_line = disc_line_curr
                    if move.move_type == 'out_refund':
                        gross_line = -gross_line
                        disc_line = -disc_line
                    move_gross += gross_line
                    move_inv_disc += disc_line

                total_inv_disc += move_inv_disc

                # Find collection write-off lines linked to this invoice's reconciliation
                receivable_lines = move.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
                counterpart_moves = (
                    receivable_lines.matched_credit_ids.credit_move_id.move_id
                    | receivable_lines.matched_debit_ids.debit_move_id.move_id
                )
                coll_amls = counterpart_moves.line_ids.filtered(
                    lambda aml: (
                        aml.parent_state == 'posted'
                        and aml.contract_line_id
                        and not aml.tax_line_id
                        and aml.account_id.account_type not in ('asset_receivable', 'liability_payable')
                    )
                )
                coll_amt = sum(coll_amls.mapped('balance'))
                disc_names = ', '.join(sorted(set(coll_amls.mapped('contract_term_id.name'))))

                invoice_cmds.append(Command.create({
                    'partner_id': move.partner_id.id,
                    'contract_id': contract.id,
                    'move_id': move.id,
                    'invoice_date': move.invoice_date or move.date,
                    'gross_amount': move_gross,
                    'invoice_discount_amount': move_inv_disc,
                    'net_invoiced_amount': move.amount_untaxed_signed,
                    'collection_discount_amount': coll_amt,
                    'discount_details': disc_names or (contract.name if move_inv_disc else ''),
                }))

            # Contract terms: Expected vs Actual in [date_from, date_to]
            for cline in contract.line_ids:
                line_start = max(self.date_from, cline.date_from)
                line_end = min(self.date_to, cline.date_to)
                if line_start > line_end:
                    continue

                # Compute expected amount in [line_start, line_end]
                if cline.application_method == 'on_invoice_line':
                    expected = c_gross * (cline.rate / 100.0) if cline.value_type == 'percentage' else 0.0
                    # Actual for invoice line is from invoices during period
                    actual = 0.0
                    for move in metrics['moves'].filtered(lambda m: m.move_type == 'out_invoice' and line_start <= (m.invoice_date or m.date) <= line_end):
                        for iline in move.invoice_line_ids.filtered(lambda l: l.display_type == 'product'):
                            if iline.discount:
                                eff_rate = min(cline.rate, iline.discount)
                                raw = iline.quantity * iline.price_unit * (eff_rate / 100.0)
                                actual += (
                                    move.currency_id._convert(raw, comp_curr, self.company_id, move.invoice_date or move.date)
                                    if move.currency_id != comp_curr else raw
                                )
                else:
                    if cline.value_type == 'fixed':
                        matching_periods = [
                            (ps, pe) for ps, pe in cline._get_periods()
                            if pe >= line_start and ps <= line_end
                        ]
                        expected = to_comp(cline.fixed_amount * len(matching_periods))
                    else:
                        if cline.calculation_basis == 'gross_sales':
                            base = c_gross
                        elif cline.calculation_basis == 'net_sales':
                            base = c_net_sales
                        elif cline.application_method == 'on_collection':
                            base = c_collected or c_net_sales
                        else:
                            base = c_net_sales
                        if cline.is_target_based:
                            target = to_comp(cline.target_amount or contract.annual_target)
                            if target and c_net_sales < target:
                                expected = 0.0
                            else:
                                expected = base * (cline.rate / 100.0)
                        else:
                            expected = base * (cline.rate / 100.0)

                    posted_amls = AccountMoveLine.search([
                        ('contract_line_id', '=', cline.id),
                        ('parent_state', '=', 'posted'),
                        ('tax_line_id', '=', False),
                        ('date', '>=', self.date_from),
                        ('date', '<=', self.date_to),
                    ]).filtered(lambda aml: aml.account_id.account_type not in ('asset_receivable', 'liability_payable'))
                    actual = sum(posted_amls.mapped('balance'))

                expected = comp_curr.round(expected)
                actual = comp_curr.round(actual)
                total_expected += expected
                total_actual += actual

                summary_cmds.append(Command.create({
                    'partner_id': contract.partner_id.id,
                    'contract_id': contract.id,
                    'contract_line_id': cline.id,
                    'term_id': cline.term_id.id,
                    'expected_amount': expected,
                    'actual_amount': actual,
                    'variance_amount': expected - actual,
                }))

        net_sales = total_gross - total_returns
        total_discounts_applied = total_actual + total_inv_disc
        net_realized = net_sales - total_actual
        disc_pct = (total_discounts_applied / total_gross * 100.0) if total_gross else 0.0

        self.write({
            'total_gross_sales': total_gross,
            'total_returns': total_returns,
            'total_net_sales': net_sales,
            'total_invoice_discounts': total_inv_disc,
            'total_expected_terms': total_expected,
            'total_actual_terms': total_actual,
            'net_realized_sales': net_realized,
            'discount_pct_of_sales': round(disc_pct, 2),
            'summary_line_ids': summary_cmds,
            'invoice_line_ids': invoice_cmds,
        })

    def action_generate_report(self):
        self.ensure_one()
        self._compute_report_data()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('تقرير تحليل عقود العملاء'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_print_pdf(self):
        self.ensure_one()
        self._compute_report_data()
        return self.env.ref('customer_contracts.action_report_customer_contract_analysis').report_action(self)


class CustomerContractPendingTermReport(models.TransientModel):
    _name = 'customer.contract.pending.term.report'
    _description = 'بنود العقود المتوقعة غير المسجلة بعد'

    company_id = fields.Many2one('res.company', string='الشركة', readonly=True)
    currency_id = fields.Many2one(related='company_id.currency_id', readonly=True)
    partner_id = fields.Many2one('res.partner', string='العميل', readonly=True)
    contract_id = fields.Many2one('customer.contract', string='العقد', readonly=True)
    contract_line_id = fields.Many2one('customer.contract.line', string='سطر العقد', readonly=True)
    term_id = fields.Many2one('customer.contract.term', string='البند', readonly=True)
    application_method = fields.Selection(related='contract_line_id.application_method', string='طريقة التطبيق', readonly=True)
    period_start = fields.Date(string='من تاريخ', readonly=True)
    period_end = fields.Date(string='إلى تاريخ', readonly=True)
    expected_amount = fields.Monetary(string='القيمة المتوقعة', currency_field='currency_id', readonly=True)
    applied_amount = fields.Monetary(string='المسجل فعلاً', currency_field='currency_id', readonly=True)
    pending_amount = fields.Monetary(string='المتبقي غير مسجل', currency_field='currency_id', readonly=True)

    @api.model
    def action_open_pending_terms(self):
        today = fields.Date.context_today(self)
        AccountMove = self.env['account.move']
        running_contracts = self.env['customer.contract'].search([
            ('state', '=', 'running'),
            ('company_id', 'in', self.env.companies.ids),
        ])
        vals_list = []
        for contract in running_contracts:
            for cline in contract.line_ids:
                if cline.application_method == 'periodic_credit_note':
                    for ps, pe in cline._get_periods():
                        if pe >= today:
                            continue
                        existing = AccountMove.search([
                            ('contract_line_id', '=', cline.id),
                            ('contract_period_start', '=', ps),
                            ('contract_period_end', '=', pe),
                            ('move_type', '=', 'out_refund'),
                            ('state', '!=', 'cancel'),
                        ], limit=1)
                        if existing:
                            continue
                        metrics = contract._get_partner_sales_metrics(ps, pe)
                        if cline.is_target_based:
                            target = cline.target_amount or contract.annual_target
                            if target and metrics['net_sales'] < target:
                                continue
                        if cline.value_type == 'fixed':
                            expected = cline.fixed_amount
                        else:
                            base = metrics['gross_sales'] if cline.calculation_basis == 'gross_sales' else metrics['net_sales']
                            expected = base * (cline.rate / 100.0)
                        expected = contract.currency_id.round(expected)
                        if expected <= 0:
                            continue
                        vals_list.append({
                            'company_id': contract.company_id.id,
                            'partner_id': contract.partner_id.id,
                            'contract_id': contract.id,
                            'contract_line_id': cline.id,
                            'term_id': cline.term_id.id,
                            'period_start': ps,
                            'period_end': pe,
                            'expected_amount': expected,
                            'applied_amount': 0.0,
                            'pending_amount': expected,
                        })
                elif cline.application_method in ('on_collection', 'on_occurrence') and cline.value_type == 'fixed':
                    if cline.remaining_amount > 0:
                        vals_list.append({
                            'company_id': contract.company_id.id,
                            'partner_id': contract.partner_id.id,
                            'contract_id': contract.id,
                            'contract_line_id': cline.id,
                            'term_id': cline.term_id.id,
                            'period_start': cline.date_from,
                            'period_end': cline.date_to,
                            'expected_amount': cline.fixed_amount,
                            'applied_amount': cline.applied_amount,
                            'pending_amount': cline.remaining_amount,
                        })

        records = self.create(vals_list) if vals_list else self.browse()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('بنود متوقعة لم تُسجّل بعد'),
            'res_model': self._name,
            'view_mode': 'list',
            'domain': [('id', 'in', records.ids)],
            'target': 'current',
        }

    def action_create_draft_credit_note(self):
        self.ensure_one()
        cn = self.contract_line_id._create_draft_credit_note(
            amount=self.pending_amount,
            period_start=self.period_start,
            period_end=self.period_end,
        )
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('إشعار دائن مسودة'),
            'res_model': 'account.move',
            'res_id': cn.id,
            'view_mode': 'form',
            'target': 'current',
        }

