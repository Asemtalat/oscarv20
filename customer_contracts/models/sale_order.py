from odoo import api, fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='عقد العميل',
        compute='_compute_contract_id',
        store=True,
        readonly=False,
        precompute=True,
        check_company=True,
        index='btree_not_null',
        domain="[('partner_id', 'child_of', partner_id), ('company_id', '=', company_id), ('state', '=', 'running')]",
    )
    allowed_pricelist_ids = fields.Many2many(
        comodel_name='product.pricelist',
        compute='_compute_allowed_pricelist_ids',
        string='قوائم الأسعار المتاحة',
    )
    available_customer_branch_ids = fields.Many2many(
        comodel_name='customer.branch',
        compute='_compute_available_customer_branch_ids',
        string='الفروع المتاحة للعميل',
    )
    customer_branch_id = fields.Many2one(
        comodel_name='customer.branch',
        string='الفرع / المنفذ',
        domain="[('id', 'in', available_customer_branch_ids)]",
        index='btree_not_null',
    )

    @api.depends('partner_id', 'partner_id.customer_branch_ids')
    def _compute_available_customer_branch_ids(self):
        for order in self:
            if order.partner_id:
                branches = order.partner_id.customer_branch_ids
                if not branches and order.partner_id.commercial_partner_id != order.partner_id:
                    branches = order.partner_id.commercial_partner_id.customer_branch_ids
                order.available_customer_branch_ids = branches
            else:
                order.available_customer_branch_ids = self.env['customer.branch']

    @api.onchange('partner_id')
    def _onchange_partner_id_clear_customer_branch(self):
        for order in self:
            if order.customer_branch_id and order.customer_branch_id not in order.available_customer_branch_ids:
                order.customer_branch_id = False

    @api.depends('partner_id', 'company_id', 'contract_id', 'contract_id.pricelist_id')
    def _compute_allowed_pricelist_ids(self):
        Pricelist = self.env['product.pricelist']
        for order in self:
            company_id = order.company_id.id or self.env.company.id
            offer_pricelists = Pricelist.search([
                ('is_offer', '=', True),
                '|',
                ('company_id', '=', False),
                ('company_id', '=', company_id),
            ])
            allowed = offer_pricelists
            if order.partner_id and order.partner_id.property_product_pricelist:
                allowed |= order.partner_id.property_product_pricelist
            if order.contract_id and order.contract_id.pricelist_id:
                allowed |= order.contract_id.pricelist_id
            order.allowed_pricelist_ids = allowed

    @api.depends('partner_id', 'partner_shipping_id', 'company_id', 'date_order')
    def _compute_contract_id(self):
        Contract = self.env['customer.contract']
        for order in self:
            if order.state not in ('draft', 'sent'):
                continue
            target_date = (order.date_order or fields.Datetime.now()).date()
            order.contract_id = Contract._find_active_contract(
                partner=order.partner_id,
                company=order.company_id,
                target_date=target_date,
                branch=order.partner_shipping_id,
            )

    @api.depends('partner_id', 'contract_id', 'contract_id.payment_term_id')
    def _compute_payment_term_id(self):
        super()._compute_payment_term_id()
        for order in self:
            if order.state in ('draft', 'sent') and order.contract_id.payment_term_id:
                order.payment_term_id = order.contract_id.payment_term_id

    @api.depends('partner_id', 'company_id', 'contract_id', 'contract_id.pricelist_id')
    def _compute_pricelist_id(self):
        super()._compute_pricelist_id()
        for order in self:
            if order.state == 'draft' and order.contract_id.pricelist_id:
                order.pricelist_id = order.contract_id.pricelist_id

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        if self.contract_id:
            vals['contract_id'] = self.contract_id.id
        if self.customer_branch_id:
            vals['customer_branch_id'] = self.customer_branch_id.id
        return vals


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    contract_discount_pct = fields.Float(
        string='خصم العقد %',
        compute='_compute_contract_discount_pct',
        store=True,
        precompute=True,
        digits='Discount',
    )
    contract_term_summary = fields.Char(
        string='بنود خصم العقد',
        compute='_compute_contract_discount_pct',
        store=True,
        precompute=True,
    )

    @api.depends(
        'order_id.contract_id',
        'order_id.date_order',
        'order_id.contract_id.line_ids.application_method',
        'order_id.contract_id.line_ids.calculation_basis',
        'order_id.contract_id.line_ids.value_type',
        'order_id.contract_id.line_ids.rate',
        'order_id.contract_id.line_ids.date_from',
        'order_id.contract_id.line_ids.date_to',
        'order_id.contract_id.line_ids.term_id',
        'product_id',
        'display_type',
        'is_downpayment',
    )
    def _compute_contract_discount_pct(self):
        for line in self:
            if (
                not line.display_type
                and line.product_id
                and not line.is_downpayment
                and line.order_id.contract_id
                and line.order_id.contract_id.state == 'running'
            ):
                order_date = (line.order_id.date_order or fields.Datetime.now()).date()
                active_lines = line.order_id.contract_id._get_active_invoice_discount_lines(order_date)
                line.contract_discount_pct = min(sum(active_lines.mapped('rate')), 100.0)
                line.contract_term_summary = ', '.join(active_lines.mapped('term_id.name'))
            else:
                line.contract_discount_pct = 0.0
                line.contract_term_summary = False

    @api.depends('product_id', 'product_uom_id', 'product_uom_qty', 'contract_discount_pct')
    def _compute_discount(self):
        super()._compute_discount()
        for line in self:
            if (
                line.contract_discount_pct
                and line.product_id
                and not line.display_type
                and not line.is_downpayment
            ):
                line.discount = min(100.0, (line.discount or 0.0) + line.contract_discount_pct)

