# -*- coding: utf-8 -*-
from odoo import api, fields, models


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    rep_employee_id = fields.Many2one(
        'hr.employee',
        string='Representative / Supervisor',
        domain="['|', ('is_app_rep', '=', True), ('is_app_supervisor', '=', True)]",
        tracking=True,
        index=True,
        help='Employee (Representative or Supervisor) operating this warehouse via the Mobile App.',
    )
    return_picking_type_id = fields.Many2one(
        'stock.picking.type',
        string='Customer Returns Operation Type',
        domain="[('warehouse_id', '=', id), ('code', '=', 'incoming')]",
        help='Incoming operation type moving stock from Customers back into this warehouse.',
    )
    gift_picking_type_id = fields.Many2one(
        'stock.picking.type',
        string='Customer Gifts Operation Type',
        domain="[('warehouse_id', '=', id), ('code', '=', 'outgoing')]",
        help='Outgoing operation type for Customer Gift Disbursement (صرف هدايا عملاء).',
    )

    def _auto_init(self):
        cr = self.env.cr
        cr.execute("""
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'stock_warehouse'
               AND column_name IN ('salesperson_id', 'rep_employee_id')
        """)
        existing_cols = {row[0] for row in cr.fetchall()}
        had_legacy_sp = 'salesperson_id' in existing_cols and 'rep_employee_id' not in existing_cols
        res = super()._auto_init()
        if had_legacy_sp:
            cr.execute("""
                UPDATE stock_warehouse sw
                   SET rep_employee_id = emp.id
                  FROM hr_employee emp
                 WHERE sw.salesperson_id IS NOT NULL
                   AND emp.user_id = sw.salesperson_id
                   AND sw.rep_employee_id IS NULL
            """)
        return res

    def ensure_customer_return_picking_type(self):
        PickingType = self.env['stock.picking.type'].sudo()
        Sequence = self.env['ir.sequence'].sudo()
        customer_loc = self.env.ref('stock.stock_location_customers')
        for wh in self:
            if wh.return_picking_type_id:
                continue
            existing = PickingType.search([
                ('warehouse_id', '=', wh.id),
                ('code', '=', 'incoming'),
                ('default_location_src_id', '=', customer_loc.id),
            ], limit=1)
            if existing:
                wh.return_picking_type_id = existing.id
                continue
            seq_code = f'stock.return.{wh.code.lower()}'
            seq = Sequence.create({
                'name': f'{wh.name} Customer Returns',
                'code': seq_code,
                'prefix': f'{wh.code}/RET/',
                'padding': 5,
                'company_id': wh.company_id.id,
            })
            ptype = PickingType.create({
                'name': 'Customer Returns',
                'code': 'incoming',
                'sequence_code': 'RET',
                'sequence_id': seq.id,
                'warehouse_id': wh.id,
                'company_id': wh.company_id.id,
                'default_location_src_id': customer_loc.id,
                'default_location_dest_id': wh.lot_stock_id.id,
                'return_picking_type_id': wh.out_type_id.id if wh.out_type_id else False,
                'use_create_lots': True,
                'use_existing_lots': True,
            })
            wh.return_picking_type_id = ptype.id
        return self.mapped('return_picking_type_id')

    def ensure_gift_picking_type(self):
        PickingType = self.env['stock.picking.type'].sudo()
        Sequence = self.env['ir.sequence'].sudo()
        customer_loc = self.env.ref('stock.stock_location_customers')
        for wh in self:
            if wh.gift_picking_type_id:
                continue
            existing = PickingType.search([
                ('warehouse_id', '=', wh.id),
                ('code', '=', 'outgoing'),
                '|',
                ('name', 'ilike', 'هدايا'),
                ('name', 'ilike', 'gift'),
            ], limit=1)
            if existing:
                wh.gift_picking_type_id = existing.id
                continue
            seq_code = f'stock.gift.{wh.code.lower()}'
            seq = Sequence.create({
                'name': f'{wh.name} Customer Gifts',
                'code': seq_code,
                'prefix': f'{wh.code}/GIFT/',
                'padding': 5,
                'company_id': wh.company_id.id,
            })
            ptype = PickingType.create({
                'name': 'صرف هدايا عملاء',
                'code': 'outgoing',
                'sequence_code': 'GIFT',
                'sequence_id': seq.id,
                'warehouse_id': wh.id,
                'company_id': wh.company_id.id,
                'default_location_src_id': wh.lot_stock_id.id,
                'default_location_dest_id': customer_loc.id,
                'use_create_lots': False,
                'use_existing_lots': True,
            })
            wh.gift_picking_type_id = ptype.id
        return self.mapped('gift_picking_type_id')

    @api.model_create_multi
    def create(self, vals_list):
        warehouses = super().create(vals_list)
        for wh in warehouses:
            if wh.rep_employee_id:
                wh.ensure_customer_return_picking_type()
        return warehouses

    def write(self, vals):
        res = super().write(vals)
        if 'rep_employee_id' in vals and vals.get('rep_employee_id'):
            for wh in self:
                wh.ensure_customer_return_picking_type()
        return res
