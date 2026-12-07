# -*- coding: utf-8 -*-
import re
from odoo import Command, _, api, fields, models


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    app_role = fields.Selection(
        selection=[
            ('supervisor', 'Supervisor (مشرف)'),
            ('representative', 'Representative (مندوب)'),
        ],
        string='Mobile App Role',
        tracking=True,
        help='Leave empty for employees who do not use the Representatives Mobile App. '
             'Setting Supervisor or Representative automatically provisions and syncs their app user.',
    )
    app_supervisor_id = fields.Many2one(
        'hr.employee',
        string='App Supervisor',
        domain="[('app_role', '=', 'supervisor'), ('id', '!=', id)]",
    )
    app_journal_id = fields.Many2one(
        'account.journal',
        string='Rep Payment Journal',
        domain="[('type', 'in', ('cash', 'bank'))]",
        help='Default cash/bank journal synced to the linked representative user.',
    )
    app_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Assigned Warehouse',
        compute='_compute_app_warehouse_id',
        inverse='_inverse_app_warehouse_id',
        store=False,
    )

    @api.depends('user_id', 'user_id.rep_warehouse_ids')
    def _compute_app_warehouse_id(self):
        for emp in self:
            emp.app_warehouse_id = emp.user_id.get_rep_warehouse() if emp.user_id else False

    def _inverse_app_warehouse_id(self):
        for emp in self:
            if not emp.user_id:
                continue
            current_whs = emp.user_id.rep_warehouse_ids
            if current_whs and emp.app_warehouse_id not in current_whs:
                current_whs.sudo().write({'salesperson_id': False})
            if emp.app_warehouse_id:
                emp.app_warehouse_id.sudo().write({'salesperson_id': emp.user_id.id})

    def _build_unique_rep_login(self):
        self.ensure_one()
        Users = self.env['res.users'].sudo()
        candidate = (self.work_email or '').strip()
        if not candidate:
            slug = re.sub(r'[^a-z0-9]+', '_', (self.name or '').lower()).strip('_') or f'emp_{self.id}'
            candidate = f'{slug}_{self.id}@rep.local'
        if not Users.search_count([('login', '=', candidate)]):
            return candidate
        idx = 1
        while Users.search_count([('login', '=', f'{candidate}.{idx}')]):
            idx += 1
        return f'{candidate}.{idx}'

    def _sync_app_user_provisioning(self):
        """Create or update the linked res.users account and API roles based on hr.employee.app_role."""
        if self.env.context.get('skip_app_user_sync'):
            return
        group_user = self.env.ref('base.group_user')
        group_delegate = self.env.ref('healthy_api.group_api_delegate')
        group_supervisor = self.env.ref('healthy_api.group_api_supervisor')
        Users = self.env['res.users'].sudo().with_context(
            no_reset_password=True,
            mail_create_nolog=True,
            mail_create_nosubscribe=True,
            tracking_disable=True,
        )

        for emp in self:
            if not emp.app_role:
                if emp.user_id:
                    emp.user_id.sudo().write({
                        'group_ids': [
                            Command.unlink(group_delegate.id),
                            Command.unlink(group_supervisor.id),
                        ],
                    })
                continue

            user = emp.user_id
            if not user:
                login = emp._build_unique_rep_login()
                user_vals = {
                    'name': emp.name,
                    'login': login,
                    'email': emp.work_email or login,
                    'password': emp.env.context.get('rep_default_password', '123456'),
                    'active': True,
                    'api_user_state': 'approved',
                    'company_id': emp.company_id.id,
                    'company_ids': [Command.set([emp.company_id.id])],
                }
                user = Users.create(user_vals)
                mobile = emp.mobile_phone or emp.work_phone
                if mobile and user.partner_id:
                    user.partner_id.sudo().write({'phone': mobile})
                emp.with_context(skip_app_user_sync=True).sudo().write({'user_id': user.id})

            group_cmds = [Command.link(group_user.id)]
            if emp.app_role == 'supervisor':
                group_cmds.append(Command.link(group_supervisor.id))
                group_cmds.append(Command.link(group_delegate.id))
            else:
                group_cmds.append(Command.link(group_delegate.id))
                group_cmds.append(Command.unlink(group_supervisor.id))

            user_update = {
                'active': True,
                'api_user_state': 'approved',
                'group_ids': group_cmds,
            }
            if emp.app_journal_id:
                user_update['rep_journal_id'] = emp.app_journal_id.id
            if emp.app_supervisor_id and emp.app_supervisor_id.user_id:
                user_update['supervisor_id'] = emp.app_supervisor_id.user_id.id
            elif emp.app_role == 'supervisor':
                user_update['supervisor_id'] = False
            user.sudo().write(user_update)

    @api.model_create_multi
    def create(self, vals_list):
        employees = super().create(vals_list)
        employees.filtered(lambda e: e.app_role)._sync_app_user_provisioning()
        return employees

    def write(self, vals):
        res = super().write(vals)
        trigger_fields = {'app_role', 'app_supervisor_id', 'app_journal_id', 'user_id', 'work_email'}
        if trigger_fields & set(vals.keys()):
            self._sync_app_user_provisioning()
        return res
