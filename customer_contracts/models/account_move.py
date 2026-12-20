from odoo import api, fields, models
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _inherit = 'account.move'

    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='عقد العميل',
        compute='_compute_contract_id',
        store=True,
        readonly=False,
        precompute=True,
        check_company=True,
        index='btree_not_null',
        copy=False,
    )
    contract_line_id = fields.Many2one(
        comodel_name='customer.contract.line',
        string='سطر العقد',
        index='btree_not_null',
        copy=False,
    )
    customer_branch_id = fields.Many2one(
        comodel_name='customer.branch',
        string='الفرع / المنفذ',
        compute='_compute_customer_branch_id',
        store=True,
        readonly=False,
        precompute=True,
        index='btree_not_null',
        copy=False,
    )
    contract_period_start = fields.Date(string='بداية فترة العقد', copy=False)
    contract_period_end = fields.Date(string='نهاية فترة العقد', copy=False)

    @api.depends('line_ids.sale_line_ids.order_id.customer_branch_id', 'move_type', 'state')
    def _compute_customer_branch_id(self):
        for move in self:
            if move.state != 'draft' or move.move_type not in ('out_invoice', 'out_refund', 'out_receipt'):
                continue
            so_branches = move.line_ids.sale_line_ids.order_id.customer_branch_id
            if so_branches and not move.customer_branch_id:
                move.customer_branch_id = so_branches[:1]

    @api.depends('partner_id', 'partner_shipping_id', 'company_id', 'invoice_date', 'date', 'move_type')
    def _compute_contract_id(self):
        Contract = self.env['customer.contract']
        for move in self:
            if move.state != 'draft' or move.move_type not in ('out_invoice', 'out_refund', 'out_receipt'):
                continue
            if move.contract_line_id:
                continue
            so_contracts = move.line_ids.sale_line_ids.order_id.contract_id
            if so_contracts:
                move.contract_id = so_contracts[:1]
                continue
            target_date = move.invoice_date or move.date or fields.Date.context_today(move)
            move.contract_id = Contract._find_active_contract(
                partner=move.partner_id,
                company=move.company_id,
                target_date=target_date,
                branch=move.partner_shipping_id,
            )

    @api.depends('partner_id', 'contract_id', 'contract_id.payment_term_id')
    def _compute_invoice_payment_term_id(self):
        super()._compute_invoice_payment_term_id()
        for move in self:
            if (
                move.state == 'draft'
                and move.move_type in ('out_invoice', 'out_receipt')
                and not move.contract_line_id
                and move.contract_id.payment_term_id
            ):
                move.invoice_payment_term_id = move.contract_id.payment_term_id

    @api.onchange('contract_id', 'invoice_date', 'date')
    def _onchange_contract_apply_line_discounts(self):
        for move in self:
            if move.state != 'draft' or move.move_type != 'out_invoice' or not move.contract_id:
                continue
            target_date = move.invoice_date or move.date or fields.Date.context_today(move)
            disc_pct = min(
                sum(move.contract_id._get_active_invoice_discount_lines(target_date).mapped('rate')),
                100.0,
            )
            if not disc_pct:
                continue
            for line in move.invoice_line_ids:
                if line.display_type == 'product' and line.product_id and not line.sale_line_ids and not line.discount:
                    line.discount = disc_pct

    def _post(self, soft=True):
        seen_single_use_lines = set()
        for move in self:
            move_single_use_lines = set()
            for aml in move.line_ids:
                cline = aml.contract_line_id
                if (
                    not cline
                    or aml.tax_line_id
                    or aml.account_id.account_type in ('asset_receivable', 'liability_payable')
                    or not cline._is_single_use_line()
                ):
                    continue
                if cline.state == 'used' or cline.id in seen_single_use_lines:
                    raise UserError(self.env._(
                        "لا يمكن ترحيل القيد لأن بند العقد (%s) تم استخدامه مسبقاً (حالة البند: مستخدم).",
                        cline.term_id.name,
                    ))
                move_single_use_lines.add(cline.id)
            seen_single_use_lines |= move_single_use_lines
        return super()._post(soft=soft)


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد',
        index='btree_not_null',
        copy=False,
    )
    contract_line_id = fields.Many2one(
        comodel_name='customer.contract.line',
        string='سطر العقد',
        index='btree_not_null',
        copy=False,
    )
    contract_term_id = fields.Many2one(
        comodel_name='customer.contract.term',
        string='بند العقد',
        related='contract_line_id.term_id',
        store=True,
        index='btree_not_null',
    )
    contract_category_id = fields.Many2one(
        comodel_name='customer.contract.term.category',
        related='contract_term_id.category_id',
        string='تصنيف البند',
        store=True,
        index='btree_not_null',
    )

    @api.onchange('product_id')
    def _onchange_product_apply_contract_discount(self):
        for line in self:
            move = line.move_id
            if (
                move.state == 'draft'
                and move.move_type == 'out_invoice'
                and move.contract_id
                and line.display_type == 'product'
                and line.product_id
                and not line.sale_line_ids
                and not line.discount
            ):
                target_date = move.invoice_date or move.date or fields.Date.context_today(line)
                disc_pct = min(
                    sum(move.contract_id._get_active_invoice_discount_lines(target_date).mapped('rate')),
                    100.0,
                )
                if disc_pct:
                    line.discount = disc_pct

    @api.model_create_multi
    def create(self, vals_list):
        Move = self.env['account.move']
        for vals in vals_list:
            if (
                vals.get('display_type') == 'product'
                and vals.get('product_id')
                and not vals.get('discount')
                and not vals.get('sale_line_ids')
                and vals.get('move_id')
            ):
                move = Move.browse(vals['move_id'])
                if move.move_type == 'out_invoice' and move.state == 'draft' and move.contract_id:
                    target_date = move.invoice_date or move.date or fields.Date.context_today(move)
                    disc_pct = min(
                        sum(move.contract_id._get_active_invoice_discount_lines(target_date).mapped('rate')),
                        100.0,
                    )
                    if disc_pct:
                        vals['discount'] = disc_pct
        return super().create(vals_list)

