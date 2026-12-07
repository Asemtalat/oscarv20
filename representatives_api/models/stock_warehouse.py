# -*- coding: utf-8 -*-
from odoo import _, api, fields, models


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    salesperson_id = fields.Many2one(
        'res.users',
        string='Salesperson (Representative)',
        domain="[('share', '=', False)]",
        tracking=True,
        help='Representative linked to this warehouse. Only stock in this warehouse is visible to them in the mobile app.',
    )
    return_picking_type_id = fields.Many2one(
        'stock.picking.type',
        string='Customer Return Operation Type',
        check_company=True,
        domain="[('warehouse_id', '=', id), ('code', '=', 'incoming')]",
        help='Operation type used for customer returns submitted by the representative from the mobile app.',
    )

    def _sync_salesperson_default_warehouse(self):
        """Keep res.users.property_warehouse_id aligned with the warehouse salesperson."""
        for wh in self:
            if wh.salesperson_id and wh.salesperson_id.property_warehouse_id != wh:
                wh.salesperson_id.sudo().with_company(wh.company_id).write({
                    'property_warehouse_id': wh.id,
                })

    def ensure_customer_return_picking_type(self):
        """Return (or create) a dedicated customer return operation type for this warehouse."""
        self.ensure_one()
        if self.return_picking_type_id and self.return_picking_type_id.exists():
            return self.return_picking_type_id

        customer_loc = self.env.ref('stock.stock_location_customers')
        PickingType = self.env['stock.picking.type'].sudo()
        existing = PickingType.search([
            ('warehouse_id', '=', self.id),
            ('code', '=', 'incoming'),
            ('default_location_src_id', '=', customer_loc.id),
            ('default_location_dest_id', '=', self.lot_stock_id.id),
        ], limit=1)
        if not existing:
            existing = PickingType.create({
                'name': 'Customer Returns (مرتجع)',
                'code': 'incoming',
                'warehouse_id': self.id,
                'sequence_code': f'{self.code}/RET/',
                'default_location_src_id': customer_loc.id,
                'default_location_dest_id': self.lot_stock_id.id,
                'use_create_lots': True,
                'use_existing_lots': True,
                'company_id': self.company_id.id,
            })
        self.sudo().write({'return_picking_type_id': existing.id})
        return existing

    @api.model_create_multi
    def create(self, vals_list):
        warehouses = super().create(vals_list)
        warehouses._sync_salesperson_default_warehouse()
        for wh in warehouses:
            if wh.salesperson_id and not wh.return_picking_type_id:
                wh.ensure_customer_return_picking_type()
        return warehouses

    def write(self, vals):
        res = super().write(vals)
        if 'salesperson_id' in vals:
            self._sync_salesperson_default_warehouse()
            for wh in self:
                if wh.salesperson_id and not wh.return_picking_type_id:
                    wh.ensure_customer_return_picking_type()
        return res
