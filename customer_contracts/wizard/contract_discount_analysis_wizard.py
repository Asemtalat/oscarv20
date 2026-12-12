from datetime import date

from odoo import Command, api, fields, models


class CustomerContractDiscountAnalysisLine(models.TransientModel):
    _name = 'customer.contract.discount.analysis.line'
    _description = 'سطر تقرير تحليل نسب خصومات العقود'

    wizard_id = fields.Many2one(
        'customer.contract.discount.analysis.wizard',
        required=True,
        ondelete='cascade',
    )
    currency_id = fields.Many2one(related='wizard_id.currency_id', readonly=True)
    contract_id = fields.Many2one('customer.contract', string='العقد', readonly=True)
    partner_id = fields.Many2one('res.partner', string='العميل', readonly=True)
    months_count = fields.Integer(string='عدد الشهور', readonly=True)
    total_fixed_discounts = fields.Monetary(
        string='إجمالي الخصومات الثابتة',
        currency_field='currency_id',
        readonly=True,
    )
    monthly_fixed_share = fields.Monetary(
        string='نصيب الشهر (÷ 12)',
        currency_field='currency_id',
        readonly=True,
    )
    period_fixed_share = fields.Monetary(
        string='نصيب الفترة',
        currency_field='currency_id',
        readonly=True,
    )
    total_sales = fields.Monetary(
        string='إجمالي المبيعات (قبل الضريبة)',
        currency_field='currency_id',
        readonly=True,
    )
    fixed_discount_pct = fields.Float(
        string='نسبة الخصومات الثابتة (%)',
        digits=(16, 4),
        readonly=True,
    )
    lines_discount_pct = fields.Float(
        string='نسبة بنود النسب (%)',
        digits=(16, 4),
        readonly=True,
    )
    actual_discount_pct = fields.Float(
        string='إجمالي النسبة الفعلية (%)',
        digits=(16, 4),
        readonly=True,
    )
    estimated_discount_pct = fields.Float(
        string='النسبة التقديرية (%)',
        digits=(16, 4),
        readonly=True,
    )
    risk_status = fields.Selection(
        selection=[
            ('safe', 'سليم'),
            ('at_risk', 'مهدد بالخسارة'),
        ],
        string='الحالة',
        readonly=True,
    )


class CustomerContractDiscountAnalysisMonth(models.TransientModel):
    _name = 'customer.contract.discount.analysis.month'
    _description = 'تفصيل مبيعات الشهور في تحليل خصومات العقود'
    _order = 'contract_id, month_key'

    wizard_id = fields.Many2one(
        'customer.contract.discount.analysis.wizard',
        required=True,
        ondelete='cascade',
    )
    currency_id = fields.Many2one(related='wizard_id.currency_id', readonly=True)
    contract_id = fields.Many2one('customer.contract', string='العقد', readonly=True)
    partner_id = fields.Many2one('res.partner', string='العميل', readonly=True)
    month_key = fields.Char(string='الشهر', readonly=True)
    sale_order_ids = fields.Many2many(
        'sale.order',
        string='أوامر البيع',
        readonly=True,
    )
    sales_amount = fields.Monetary(
        string='مبيعات الشهر (قبل الضريبة)',
        currency_field='currency_id',
        readonly=True,
    )

    def action_open_sale_orders(self):
        self.ensure_one()
        orders = self.sale_order_ids
        if not orders:
            return False
        if len(orders) == 1:
            return {
                'type': 'ir.actions.act_window',
                'name': orders.name,
                'res_model': 'sale.order',
                'res_id': orders.id,
                'view_mode': 'form',
                'target': 'current',
            }
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('أوامر البيع - %s', self.month_key or ''),
            'res_model': 'sale.order',
            'view_mode': 'list,form',
            'domain': [('id', 'in', orders.ids)],
            'target': 'current',
        }


class CustomerContractDiscountAnalysisWizard(models.TransientModel):
    _name = 'customer.contract.discount.analysis.wizard'
    _description = 'تقرير تحليل نسب الخصومات الفعلية مقابل التقديرية'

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
        compute='_compute_contract_id',
        store=True,
        readonly=True,
    )

    line_ids = fields.One2many(
        'customer.contract.discount.analysis.line',
        'wizard_id',
        string='ملخص العقود',
    )
    month_line_ids = fields.One2many(
        'customer.contract.discount.analysis.month',
        'wizard_id',
        string='مبيعات الشهور',
    )

    @api.depends('partner_id', 'company_id')
    def _compute_contract_id(self):
        Contract = self.env['customer.contract']
        for wizard in self:
            if not wizard.partner_id:
                wizard.contract_id = False
                continue
            contract = Contract._find_running_contract(
                partner=wizard.partner_id,
                company=wizard.company_id,
            )
            if not contract:
                contract = Contract.search([
                    ('partner_id', '=', wizard.partner_id.commercial_partner_id.id),
                    ('company_id', '=', wizard.company_id.id),
                ], order='date_start desc, id desc', limit=1)
            wizard.contract_id = contract

    def action_compute(self):
        self.ensure_one()
        Contract = self.env['customer.contract']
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
        summary_cmds = [Command.clear()]
        month_cmds = [Command.clear()]

        for contract in contracts:
            analysis = contract._compute_period_discount_analysis(self.date_from, self.date_to)

            def to_comp(val):
                if contract.currency_id and comp_curr and contract.currency_id != comp_curr:
                    return contract.currency_id._convert(
                        val, comp_curr, self.company_id, self.date_to
                    )
                return val

            summary_cmds.append(Command.create({
                'contract_id': contract.id,
                'partner_id': contract.partner_id.id,
                'months_count': analysis['months'],
                'total_fixed_discounts': to_comp(analysis['total_fixed']),
                'monthly_fixed_share': to_comp(analysis['monthly_share']),
                'period_fixed_share': to_comp(analysis['period_fixed_share']),
                'total_sales': to_comp(analysis['total_sales']),
                'fixed_discount_pct': analysis['fixed_pct'],
                'lines_discount_pct': analysis['lines_pct'],
                'actual_discount_pct': analysis['actual_pct'],
                'estimated_discount_pct': analysis['estimated_pct'],
                'risk_status': 'at_risk' if analysis['is_at_risk'] else 'safe',
            }))

            # Group sales by calendar month for transparency
            monthly_totals = {}
            monthly_orders = {}
            for order in analysis['orders']:
                mkey = order.date_order.strftime('%Y-%m')
                amt = order.amount_untaxed
                if order.currency_id and comp_curr and order.currency_id != comp_curr:
                    amt = order.currency_id._convert(
                        amt, comp_curr, self.company_id, order.date_order.date()
                    )
                monthly_totals[mkey] = monthly_totals.get(mkey, 0.0) + amt
                monthly_orders.setdefault(mkey, []).append(order.id)

            for mkey, sales_amt in sorted(monthly_totals.items()):
                month_cmds.append(Command.create({
                    'contract_id': contract.id,
                    'partner_id': contract.partner_id.id,
                    'month_key': mkey,
                    'sale_order_ids': [Command.set(monthly_orders.get(mkey, []))],
                    'sales_amount': sales_amt,
                }))

            # Keep contract-level stored status synchronized with the computed period check
            contract.with_context(skip_contract_lock_check=True).write({
                'actual_discount_pct': analysis['actual_pct'],
                'is_at_risk': analysis['is_at_risk'],
                'risk_status': 'at_risk' if analysis['is_at_risk'] else 'safe',
            })

        self.write({
            'line_ids': summary_cmds,
            'month_line_ids': month_cmds,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('تقرير تحليل نسب الخصومات'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'current',
        }

