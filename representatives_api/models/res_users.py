# -*- coding: utf-8 -*-
from odoo import fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    rep_journal_id = fields.Many2one(
        'account.journal',
        string='Representative Payment Journal',
        domain="[('type', 'in', ('cash', 'bank'))]",
        check_company=True,
        help='Default cash/bank journal assigned automatically when this representative records customer payments.',
    )
    rep_warehouse_ids = fields.One2many(
        'stock.warehouse',
        'salesperson_id',
        string='Assigned Warehouses',
    )

    def get_rep_warehouse(self):
        """Return the active warehouse assigned to this representative."""
        self.ensure_one()
        company = self.company_id or self.env.company
        assigned = self.rep_warehouse_ids.filtered(lambda w: w.company_id == company)
        if assigned:
            return assigned[:1]
        if self.rep_warehouse_ids:
            return self.rep_warehouse_ids[:1]
        if self.property_warehouse_id:
            return self.property_warehouse_id
        return self.env['stock.warehouse']
