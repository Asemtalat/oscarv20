# -*- coding: utf-8 -*-
import secrets

from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError


class HrEmployeeCategory(models.Model):
    _inherit = 'hr.employee.category'

    is_salesperson_group = fields.Boolean(
        string='Salesperson Group',
        default=False,
        help='Employees tagged with this group appear in Salesperson, Team Leader, and Salespersons selections across the system.',
    )


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    is_app_supervisor = fields.Boolean(
        string='Mobile App Supervisor',
        default=False,
        tracking=True,
        help='Grant Mobile App access with Supervisor role without creating an Odoo user.',
    )
    is_app_rep = fields.Boolean(
        string='Mobile App Representative',
        default=False,
        tracking=True,
        help='Grant Mobile App access with Representative role without creating an Odoo user.',
    )
    is_salesperson_member = fields.Boolean(
        string='Salesperson Group Member',
        compute='_compute_is_salesperson_member',
        store=True,
        index=True,
        compute_sudo=True,
        help='Automatically enabled when the employee is marked as Mobile App Representative or belongs to the Salespersons employee group.',
    )
    app_role = fields.Selection(
        selection=[
            ('supervisor', 'Supervisor (مشرف)'),
            ('representative', 'Representative (مندوب)'),
        ],
        string='Mobile App Role',
        compute='_compute_app_role',
        store=True,
        readonly=True,
    )
    app_login = fields.Char(
        string='App Login',
        copy=False,
        index=True,
        tracking=True,
        help='Login username/email for the Mobile App. If empty, Work Email or Mobile Phone is accepted.',
    )
    app_password_hash = fields.Char(
        string='App Password Hash',
        copy=False,
        groups='base.group_system',
    )
    app_password = fields.Char(
        string='App Password',
        compute='_compute_app_password',
        inverse='_inverse_app_password',
        copy=False,
        store=False,
        help='Set or reset the employee Mobile App password (stored as a secure hash).',
    )
    has_app_password = fields.Boolean(
        string='Password Configured',
        compute='_compute_has_app_password',
    )
    app_daily_token = fields.Char(
        string='Daily API Token',
        copy=False,
        readonly=True,
        index=True,
    )
    app_token_date = fields.Date(
        string='Daily Token Date',
        copy=False,
        readonly=True,
    )
    area_name = fields.Char(
        string='Territory / Area',
        tracking=True,
    )
    app_supervisor_id = fields.Many2one(
        'hr.employee',
        string='Assigned Supervisor',
        domain="[('is_app_supervisor', '=', True), ('id', '!=', id)]",
        tracking=True,
        help='Direct Supervisor responsible for this Mobile Representative.',
    )
    app_subordinate_ids = fields.One2many(
        'hr.employee',
        'app_supervisor_id',
        string='Assigned Representatives',
        readonly=True,
    )
    app_journal_id = fields.Many2one(
        'account.journal',
        string='Rep Payment Journal',
        domain="[('type', 'in', ('cash', 'bank'))]",
        tracking=True,
        help='Default cash/bank journal used when this employee collects customer payments.',
    )
    app_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Assigned Warehouse',
        compute='_compute_app_warehouse_id',
        inverse='_inverse_app_warehouse_id',
        store=False,
        help='Van/field warehouse assigned directly to this employee.',
    )
    app_customer_count = fields.Integer(compute='_compute_app_activity_counts')
    app_order_count = fields.Integer(compute='_compute_app_activity_counts')
    app_invoice_count = fields.Integer(compute='_compute_app_activity_counts')
    app_payment_count = fields.Integer(compute='_compute_app_activity_counts')
    app_delivery_count = fields.Integer(compute='_compute_app_activity_counts')
    app_return_count = fields.Integer(compute='_compute_app_activity_counts')

    # Per-employee Mobile App module visibility permissions
    app_show_products = fields.Boolean(string='Show Products', default=True)
    app_show_customers = fields.Boolean(string='Show Customers', default=True)
    app_show_orders = fields.Boolean(string='Show Sales Orders', default=True)
    app_show_deliveries = fields.Boolean(string='Show Deliveries', default=True)
    app_show_invoices = fields.Boolean(string='Show Invoices', default=True)
    app_show_payments = fields.Boolean(string='Show Payments', default=True)
    app_show_returns = fields.Boolean(string='Show Returns', default=True)
    app_show_gifts = fields.Boolean(string='Show Gift Disbursement', default=True)
    app_show_routes = fields.Boolean(string='Show Routes & Visits', default=True)
    app_show_loans = fields.Boolean(string='Show Loans & Advances', default=True)
    app_show_leaves = fields.Boolean(string='Show Leaves & Missions', default=True)

    def _auto_init(self):
        cr = self.env.cr
        cr.execute("""
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'hr_employee'
               AND column_name IN ('app_role', 'is_app_supervisor', 'is_app_rep')
        """)
        existing_cols = {row[0] for row in cr.fetchall()}
        had_legacy_role = 'app_role' in existing_cols and 'is_app_supervisor' not in existing_cols
        res = super()._auto_init()
        if had_legacy_role:
            cr.execute("""
                UPDATE hr_employee
                   SET is_app_supervisor = (app_role = 'supervisor'),
                       is_app_rep = (app_role = 'representative')
                 WHERE app_role IN ('supervisor', 'representative')
            """)
        return res

    @api.depends('is_app_supervisor', 'is_app_rep')
    def _compute_app_role(self):
        for emp in self:
            if emp.is_app_supervisor:
                emp.app_role = 'supervisor'
            elif emp.is_app_rep:
                emp.app_role = 'representative'
            else:
                emp.app_role = False

    def _compute_app_password(self):
        for emp in self:
            emp.app_password = False

    def _inverse_app_password(self):
        for emp in self:
            raw_pwd = emp.app_password
            if raw_pwd:
                emp.set_app_password(raw_pwd)

    def set_app_password(self, raw_password):
        self.ensure_one()
        if not raw_password or len(raw_password) < 8:
            raise ValidationError(_('The mobile app password must be at least 8 characters long.'))
        crypt_ctx = self.env['res.users']._crypt_context()
        self.sudo().write({
            'app_password_hash': crypt_ctx.hash(raw_password),
            'app_daily_token': False,
            'app_token_date': False,
        })

    @api.depends('app_password_hash')
    def _compute_has_app_password(self):
        for emp in self.sudo():
            emp.has_app_password = bool(emp.app_password_hash)

    def _compute_app_warehouse_id(self):
        Warehouse = self.env['stock.warehouse'].sudo()
        emp_ids = self.ids
        wh_by_emp = {}
        if emp_ids:
            for wh in Warehouse.search([('rep_employee_id', 'in', emp_ids)], order='id asc'):
                wh_by_emp.setdefault(wh.rep_employee_id.id, wh.id)
        for emp in self:
            emp.app_warehouse_id = wh_by_emp.get(emp.id, False)

    def _inverse_app_warehouse_id(self):
        Warehouse = self.env['stock.warehouse'].sudo()
        for emp in self:
            target_wh = emp.app_warehouse_id
            prev_whs = Warehouse.search([('rep_employee_id', '=', emp.id)])
            to_clear = prev_whs - target_wh if target_wh else prev_whs
            if to_clear:
                to_clear.write({'rep_employee_id': False})
            if target_wh and target_wh.rep_employee_id != emp:
                target_wh.write({'rep_employee_id': emp.id})

    def _compute_app_activity_counts(self):
        for emp in self:
            emp.app_customer_count = self.env['res.partner'].sudo().search_count([
                ('rep_employee_id', '=', emp.id), ('customer_rank', '>', 0),
            ])
            emp.app_order_count = self.env['sale.order'].sudo().search_count([
                ('rep_employee_id', '=', emp.id),
            ])
            emp.app_invoice_count = self.env['account.move'].sudo().search_count([
                ('rep_employee_id', '=', emp.id),
                ('move_type', 'in', ('out_invoice', 'out_refund', 'out_receipt')),
            ])
            emp.app_payment_count = self.env['account.payment'].sudo().search_count([
                ('rep_employee_id', '=', emp.id),
            ])
            emp.app_delivery_count = self.env['stock.picking'].sudo().search_count([
                ('rep_employee_id', '=', emp.id), ('picking_type_code', '=', 'outgoing'),
            ])
            emp.app_return_count = self.env['stock.picking'].sudo().search_count([
                ('rep_employee_id', '=', emp.id), ('picking_type_code', '=', 'incoming'),
            ])

    def _action_view_app_records(self, model_name, label, domain):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': label,
            'res_model': model_name,
            'view_mode': 'list,form',
            'domain': domain,
        }

    def action_view_app_customers(self):
        self.ensure_one()
        return self._action_view_app_records(
            'res.partner', 'Customers', [('rep_employee_id', '=', self.id), ('customer_rank', '>', 0)],
        )

    def action_view_app_orders(self):
        self.ensure_one()
        return self._action_view_app_records(
            'sale.order', 'Sales Orders', [('rep_employee_id', '=', self.id)],
        )

    def action_view_app_invoices(self):
        self.ensure_one()
        return self._action_view_app_records(
            'account.move', 'Customer Invoices and Credit Notes', [
                ('rep_employee_id', '=', self.id),
                ('move_type', 'in', ('out_invoice', 'out_refund', 'out_receipt')),
            ],
        )

    def action_view_app_payments(self):
        self.ensure_one()
        return self._action_view_app_records(
            'account.payment', 'Payments', [('rep_employee_id', '=', self.id)],
        )

    def action_view_app_deliveries(self):
        self.ensure_one()
        return self._action_view_app_records(
            'stock.picking', 'Deliveries', [
                ('rep_employee_id', '=', self.id), ('picking_type_code', '=', 'outgoing'),
            ],
        )

    def action_view_app_returns(self):
        self.ensure_one()
        return self._action_view_app_records(
            'stock.picking', 'Customer Returns', [
                ('rep_employee_id', '=', self.id), ('picking_type_code', '=', 'incoming'),
            ],
        )

    @api.onchange('is_app_supervisor')
    def _onchange_is_app_supervisor(self):
        if self.is_app_supervisor:
            self.is_app_rep = False
            self.app_supervisor_id = False

    @api.onchange('is_app_rep')
    def _onchange_is_app_rep(self):
        if self.is_app_rep:
            self.is_app_supervisor = False

    @api.constrains('is_app_supervisor', 'is_app_rep', 'app_supervisor_id', 'app_login')
    def _check_app_config(self):
        for emp in self:
            if emp.is_app_supervisor and emp.is_app_rep:
                raise ValidationError(_('An employee cannot be both App Supervisor and App Representative at the same time.'))
            if emp.app_supervisor_id:
                if emp.app_supervisor_id == emp:
                    raise ValidationError(_('An employee cannot be their own App Supervisor.'))
                if not emp.app_supervisor_id.is_app_supervisor:
                    raise ValidationError(_('App Supervisor must have the "App Supervisor" checkbox enabled.'))
            if emp.app_login:
                dup = self.sudo().search([
                    ('id', '!=', emp.id),
                    ('app_login', '=', emp.app_login.strip()),
                ], limit=1)
                if dup:
                    raise ValidationError(_('App Login "%s" is already assigned to employee %s.', emp.app_login, dup.name))

    def has_app_access(self):
        self.ensure_one()
        return bool(self.active and (self.is_app_supervisor or self.is_app_rep))

    def verify_app_password(self, raw_password):
        self.ensure_one()
        emp_sudo = self.sudo()
        if not raw_password or not emp_sudo.app_password_hash:
            return False
        return self.env['res.users']._crypt_context().verify(raw_password, emp_sudo.app_password_hash)

    def generate_app_daily_token(self):
        self.ensure_one()
        today = fields.Date.context_today(self)
        new_token = secrets.token_urlsafe(32)
        cr = self.env.cr
        # Atomic single-row update only when token is missing or expired,
        # avoiding ORM write contention when multiple devices log in together.
        cr.execute(
            """
            UPDATE hr_employee
               SET app_daily_token = %s,
                   app_token_date = %s
             WHERE id = %s
               AND (app_daily_token IS NULL OR app_token_date IS DISTINCT FROM %s)
         RETURNING app_daily_token
            """,
            (new_token, today, self.id, today),
        )
        row = cr.fetchone()
        if row:
            self.invalidate_recordset(['app_daily_token', 'app_token_date'])
            return row[0]
        cr.execute(
            "SELECT app_daily_token FROM hr_employee WHERE id = %s",
            (self.id,),
        )
        existing = cr.fetchone()
        return existing[0] if existing and existing[0] else new_token

    def get_app_warehouse(self):
        self.ensure_one()
        Warehouse = self.env['stock.warehouse'].sudo()
        domain = [('rep_employee_id', '=', self.id)]
        if self.company_id:
            wh = Warehouse.search(domain + [('company_id', '=', self.company_id.id)], limit=1)
            if wh:
                return wh
        return Warehouse.search(domain, limit=1)

    @api.depends('is_app_rep', 'category_ids', 'category_ids.is_salesperson_group')
    def _compute_is_salesperson_member(self):
        for rec in self:
            rec.is_salesperson_member = bool(
                rec.is_app_rep or any(rec.category_ids.mapped('is_salesperson_group'))
            )

    @api.model
    def _get_salesperson_group(self):
        Category = self.env['hr.employee.category'].sudo()
        group = self.env.ref('representatives_api.employee_category_sales_rep', raise_if_not_found=False)
        if group and group.exists():
            if not group.is_salesperson_group:
                group.write({'is_salesperson_group': True})
            return group
        group = Category.search([('is_salesperson_group', '=', True)], limit=1)
        if group:
            return group
        return Category.create({
            'name': 'مندوبين المبيعات (Salespersons)',
            'is_salesperson_group': True,
        })

    @api.model
    def _sync_existing_rep_groups(self):
        """Ensure all existing Mobile App Representatives are linked to the Salespersons group on install/upgrade."""
        group = self._get_salesperson_group()
        reps = self.sudo().search([('is_app_rep', '=', True)])
        to_link = reps.filtered(lambda e: group.id not in e.category_ids.ids)
        if to_link:
            to_link.with_context(skip_rep_group_sync=True).write({
                'category_ids': [Command.link(group.id)],
            })
        if reps:
            reps._compute_is_salesperson_member()

    @api.onchange('is_app_rep')
    def _onchange_is_app_rep_group(self):
        group = self._get_salesperson_group()
        for rec in self:
            if rec.is_app_rep:
                if group.id not in rec.category_ids.ids:
                    rec.category_ids = [Command.link(group.id)]
            elif group.id in rec.category_ids.ids:
                # The checkbox owns this group's membership. Leave any other
                # salesperson groups that were assigned independently intact.
                rec.category_ids = [Command.unlink(group.id)]

    @api.model_create_multi
    def create(self, vals_list):
        group = self._get_salesperson_group()
        for vals in vals_list:
            if vals.get('app_login'):
                vals['app_login'] = vals['app_login'].strip()
            if vals.get('is_app_rep') and not self.env.context.get('skip_rep_group_sync'):
                commands = list(vals.get('category_ids') or [])
                commands.append(Command.link(group.id))
                vals['category_ids'] = commands
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('app_login'):
            vals = dict(vals, app_login=vals['app_login'].strip())
        if vals.get('is_app_supervisor'):
            vals = dict(vals, is_app_rep=False, app_supervisor_id=False)
        elif vals.get('is_app_rep'):
            vals = dict(vals, is_app_supervisor=False)

        sync_needed = 'is_app_rep' in vals and not self.env.context.get('skip_rep_group_sync')
        if 'is_app_supervisor' in vals or 'is_app_rep' in vals:
            # Invalidate existing daily tokens if access flags change
            res = super().write(vals)
            for emp in self.sudo():
                if not (emp.is_app_supervisor or emp.is_app_rep) and emp.app_daily_token:
                    super(HrEmployee, emp).write({'app_daily_token': False, 'app_token_date': False})
        else:
            res = super().write(vals)

        if sync_needed:
            group = self._get_salesperson_group()
            if vals.get('is_app_rep'):
                to_link = self.sudo().filtered(lambda e: group.id not in e.category_ids.ids)
                if to_link:
                    to_link.with_context(skip_rep_group_sync=True).write({
                        'category_ids': [Command.link(group.id)],
                    })
            else:
                to_unlink = self.sudo().filtered(lambda e: group.id in e.category_ids.ids)
                if to_unlink:
                    to_unlink.with_context(skip_rep_group_sync=True).write({
                        'category_ids': [Command.unlink(group.id)],
                    })
        return res
