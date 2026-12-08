# -*- coding: utf-8 -*-
from odoo import fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    rep_employee_id = fields.Many2one(
        'hr.employee',
        string='Mobile Representative',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help='Representative or Supervisor employee linked to this customer from the Mobile App.',
    )


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    rep_employee_id = fields.Many2one(
        'hr.employee',
        string='Mobile Representative',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help='Employee who created or confirmed this order from the Mobile App.',
    )

    def _prepare_invoice(self):
        invoice_vals = super()._prepare_invoice()
        if self.rep_employee_id:
            invoice_vals['rep_employee_id'] = self.rep_employee_id.id
        return invoice_vals

    def _action_confirm(self):
        res = super()._action_confirm()
        for order in self:
            if order.rep_employee_id and order.picking_ids:
                to_stamp = order.picking_ids.filtered(lambda p: not p.rep_employee_id)
                if to_stamp:
                    to_stamp.sudo().write({'rep_employee_id': order.rep_employee_id.id})
        return res


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    rep_employee_id = fields.Many2one(
        'hr.employee',
        string='Mobile Representative',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help='Employee who handled or validated this stock transfer from the Mobile App.',
    )

    def _create_backorder(self):
        backorders = super()._create_backorder()
        for backorder in backorders:
            if not backorder.rep_employee_id and backorder.backorder_id and backorder.backorder_id.rep_employee_id:
                backorder.sudo().write({'rep_employee_id': backorder.backorder_id.rep_employee_id.id})
        return backorders


class AccountMove(models.Model):
    _inherit = 'account.move'

    rep_employee_id = fields.Many2one(
        'hr.employee',
        string='Mobile Representative',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help='Employee who created or issued this invoice/credit note from the Mobile App.',
    )

    def _reverse_moves(self, default_values_list=None, cancel=False):
        if default_values_list is None:
            default_values_list = [{} for _ in self]
        enriched_defaults = []
        for move, vals in zip(self, default_values_list):
            v = dict(vals or {})
            if move.rep_employee_id and 'rep_employee_id' not in v:
                v['rep_employee_id'] = move.rep_employee_id.id
            enriched_defaults.append(v)
        return super()._reverse_moves(default_values_list=enriched_defaults, cancel=cancel)


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    rep_employee_id = fields.Many2one(
        'hr.employee',
        string='Mobile Representative',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help='Employee who collected or registered this payment from the Mobile App.',
    )
