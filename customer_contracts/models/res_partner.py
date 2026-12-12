from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    contract_ids = fields.One2many(
        comodel_name='customer.contract',
        inverse_name='partner_id',
        string='عقود العميل',
    )
    contract_count = fields.Integer(
        string='عدد العقود',
        compute='_compute_contract_summary',
    )
    active_contract_id = fields.Many2one(
        comodel_name='customer.contract',
        string='العقد الساري',
        compute='_compute_contract_summary',
    )
    active_contract_name = fields.Char(
        string='رقم العقد الساري',
        compute='_compute_contract_summary',
    )
    customer_branch_ids = fields.Many2many(
        comodel_name='customer.branch',
        relation='res_partner_customer_branch_rel',
        column1='partner_id',
        column2='branch_id',
        string='الفروع / المنافذ',
    )

    @api.depends('contract_ids.state', 'contract_ids.date_start', 'contract_ids.date_end', 'contract_ids.company_id')
    def _compute_contract_summary(self):
        today = fields.Date.context_today(self)
        Contract = self.env['customer.contract']
        for partner in self:
            commercial = partner.commercial_partner_id
            all_contracts = Contract.search([
                ('partner_id', '=', commercial.id),
                ('company_id', 'in', self.env.companies.ids),
            ], order='date_start desc, id desc')
            partner.contract_count = len(all_contracts)
            running = all_contracts.filtered(
                lambda c: c.state == 'running' and c.date_start <= today <= c.date_end
            )[:1]
            partner.active_contract_id = running
            partner.active_contract_name = running.name if running else False

    def action_view_contracts(self):
        self.ensure_one()
        commercial = self.commercial_partner_id
        action = {
            'type': 'ir.actions.act_window',
            'name': self.env._('عقود العميل - %s', commercial.display_name),
            'res_model': 'customer.contract',
            'view_mode': 'list,form',
            'domain': [('partner_id', '=', commercial.id)],
            'context': {'default_partner_id': commercial.id},
        }
        if self.contract_count == 1:
            contract = self.env['customer.contract'].search([('partner_id', '=', commercial.id)], limit=1)
            if contract:
                action.update({'view_mode': 'form', 'res_id': contract.id})
        return action

    def action_view_active_contract(self):
        self.ensure_one()
        if not self.active_contract_id:
            return self.action_view_contracts()
        return {
            'type': 'ir.actions.act_window',
            'name': self.active_contract_id.display_name,
            'res_model': 'customer.contract',
            'res_id': self.active_contract_id.id,
            'view_mode': 'form',
        }

