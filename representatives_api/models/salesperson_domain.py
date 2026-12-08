# -*- coding: utf-8 -*-
from odoo import api, fields, models

SALESPERSON_EMP_DOMAIN = "[('is_salesperson_member', '=', True)]"


class ResPartner(models.Model):
    _inherit = 'res.partner'

    salesperson_emp_id = fields.Many2one(
        'hr.employee',
        string='Salesperson',
        domain=SALESPERSON_EMP_DOMAIN,
        tracking=True,
        help='Salesperson selected from the Salespersons employee group (without consuming an Odoo user license).',
    )


class CrmTeam(models.Model):
    _inherit = 'crm.team'

    team_leader_emp_id = fields.Many2one(
        'hr.employee',
        string='Team Leader',
        domain=SALESPERSON_EMP_DOMAIN,
        tracking=True,
        help='Team Leader selected from the Salespersons employee group (without consuming an Odoo user license).',
    )
    member_employee_ids = fields.Many2many(
        'hr.employee',
        string='Salespersons',
        domain=SALESPERSON_EMP_DOMAIN,
        help='Salespersons assigned to this team from the Salespersons employee group.',
    )


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    sales_person = fields.Many2one(
        'hr.employee',
        string='Salesperson',
        domain=SALESPERSON_EMP_DOMAIN,
        tracking=True,
        help='Salesperson selected from the Salespersons employee group (without consuming an Odoo user license).',
    )

    @api.onchange('partner_id')
    def _onchange_partner_id_salesperson_emp(self):
        for order in self:
            emp = order.partner_id.salesperson_emp_id
            if emp and emp.is_salesperson_member:
                order.sales_person = emp

    def _prepare_invoice(self):
        invoice_vals = super()._prepare_invoice()
        if self.sales_person:
            invoice_vals['salesperson_emp_id'] = self.sales_person.id
        return invoice_vals


class AccountMove(models.Model):
    _inherit = 'account.move'

    salesperson_emp_id = fields.Many2one(
        'hr.employee',
        string='Salesperson',
        domain=SALESPERSON_EMP_DOMAIN,
        tracking=True,
        help='Salesperson selected from the Salespersons employee group (without consuming an Odoo user license).',
    )

    @api.onchange('partner_id')
    def _onchange_partner_id_salesperson_emp(self):
        for move in self:
            if move.move_type in ('out_invoice', 'out_refund', 'out_receipt') and not move.salesperson_emp_id:
                emp = move.partner_id.salesperson_emp_id
                if emp and emp.is_salesperson_member:
                    move.salesperson_emp_id = emp

    def _reverse_moves(self, default_values_list=None, cancel=False):
        if default_values_list is None:
            default_values_list = [{} for _ in self]
        enriched_defaults = []
        for move, vals in zip(self, default_values_list):
            v = dict(vals or {})
            if move.salesperson_emp_id and 'salesperson_emp_id' not in v:
                v['salesperson_emp_id'] = move.salesperson_emp_id.id
            enriched_defaults.append(v)
        return super()._reverse_moves(default_values_list=enriched_defaults, cancel=cancel)


class SaleReport(models.Model):
    _inherit = 'sale.report'

    sales_person_emp_id = fields.Many2one(
        'hr.employee',
        string='Salesperson',
        readonly=True,
    )

    def _select_additional_fields(self):
        res = super()._select_additional_fields()
        res['sales_person_emp_id'] = 'COALESCE(s.sales_person, s.rep_employee_id)'
        return res

    def _group_by_sale(self):
        res = super()._group_by_sale()
        return f'{res}, s.sales_person, s.rep_employee_id'


class AccountInvoiceReport(models.Model):
    _inherit = 'account.invoice.report'

    salesperson_emp_id = fields.Many2one(
        'hr.employee',
        string='Salesperson',
        readonly=True,
    )

    @api.model
    def _select(self):
        return f'{super()._select()}, COALESCE(move.salesperson_emp_id, move.rep_employee_id) AS salesperson_emp_id'

    @api.model
    def _group_by(self):
        return f'{super()._group_by()}, move.salesperson_emp_id, move.rep_employee_id'
