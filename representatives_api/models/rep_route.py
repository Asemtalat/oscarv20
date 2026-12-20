# -*- coding: utf-8 -*-
import math

from odoo import _, api, fields, models


def _haversine_meters(lat1, lon1, lat2, lon2):
    """Return distance in meters between two WGS84 coordinates."""
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return 0.0
    if not (lat1 or lon1) or not (lat2 or lon2):
        return 0.0
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * radius * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


class ResPartner(models.Model):
    _inherit = 'res.partner'

    rep_latitude = fields.Float(
        string='GPS Latitude',
        digits=(10, 7),
        tracking=True,
        help='Registered customer GPS latitude for route planning and visit verification.',
    )
    rep_longitude = fields.Float(
        string='GPS Longitude',
        digits=(10, 7),
        tracking=True,
        help='Registered customer GPS longitude for route planning and visit verification.',
    )
    rep_location_updated_at = fields.Datetime(
        string='Location Recorded At',
        readonly=True,
        copy=False,
    )
    rep_location_updated_by = fields.Many2one(
        'hr.employee',
        string='Location Recorded By',
        readonly=True,
        copy=False,
    )
    rep_google_maps_url = fields.Char(
        string='Google Maps URL',
        compute='_compute_rep_google_maps_url',
    )

    @api.depends('rep_latitude', 'rep_longitude')
    def _compute_rep_google_maps_url(self):
        for partner in self:
            if partner.rep_latitude or partner.rep_longitude:
                partner.rep_google_maps_url = f'https://www.google.com/maps?q={partner.rep_latitude},{partner.rep_longitude}'
            else:
                partner.rep_google_maps_url = False

    def action_open_rep_google_maps(self):
        self.ensure_one()
        if not (self.rep_latitude or self.rep_longitude):
            return False
        return {
            'type': 'ir.actions.act_url',
            'url': f'https://www.google.com/maps?q={self.rep_latitude},{self.rep_longitude}',
            'target': 'new',
        }


class RepRoutePlan(models.Model):
    _name = 'rep.route.plan'
    _description = 'Representative Route Plan (خط السير)'
    _order = 'schedule_type, day_of_week, route_date, id desc'

    name = fields.Char(string='Route Name', required=True)
    active = fields.Boolean(default=True)
    assignment_type = fields.Selection(
        selection=[
            ('employee', 'Representative (مندوب)'),
            ('team', 'Sales Team (فريق مبيعات)'),
        ],
        string='Assign To',
        required=True,
        default='employee',
    )
    employee_id = fields.Many2one(
        'hr.employee',
        string='Representative',
        domain="['|', ('is_app_rep', '=', True), ('is_app_supervisor', '=', True)]",
        index=True,
    )
    team_id = fields.Many2one(
        'crm.team',
        string='Sales Team',
        index=True,
    )
    schedule_type = fields.Selection(
        selection=[
            ('weekly', 'Weekly Day (يوم أسبوعي)'),
            ('daily', 'Specific Date (تاريخ محدد)'),
        ],
        string='Schedule Type',
        required=True,
        default='weekly',
    )
    day_of_week = fields.Selection(
        selection=[
            ('5', 'Saturday (السبت)'),
            ('6', 'Sunday (الأحد)'),
            ('0', 'Monday (الإثنين)'),
            ('1', 'Tuesday (الثلاثاء)'),
            ('2', 'Wednesday (الأربعاء)'),
            ('3', 'Thursday (الخميس)'),
            ('4', 'Friday (الجمعة)'),
        ],
        string='Day of Week',
        default='5',
    )
    route_date = fields.Date(string='Specific Date', index=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        index=True,
    )
    line_ids = fields.One2many(
        'rep.route.plan.line',
        'route_id',
        string='Scheduled Customers',
    )
    partner_count = fields.Integer(
        string='Customers Count',
        compute='_compute_partner_count',
    )
    notes = fields.Text(string='Notes')

    @api.depends('line_ids')
    def _compute_partner_count(self):
        for route in self:
            route.partner_count = len(route.line_ids)

    @api.model
    def _matching_routes_for_employee(self, employee, target_date=None):
        """Return active route plans assigned to the employee (directly or via Sales Team) for target_date."""
        if not employee:
            return self.browse()
        if not target_date:
            target_date = fields.Date.context_today(self)
        weekday = str(target_date.weekday())

        team_ids = self.env['crm.team'].sudo().search([
            '|',
            ('member_employee_ids', 'in', employee.id),
            ('team_leader_emp_id', '=', employee.id),
        ]).ids

        if team_ids:
            assign_domain = [
                '|',
                '&', ('assignment_type', '=', 'employee'), ('employee_id', '=', employee.id),
                '&', ('assignment_type', '=', 'team'), ('team_id', 'in', team_ids),
            ]
        else:
            assign_domain = [
                ('assignment_type', '=', 'employee'),
                ('employee_id', '=', employee.id),
            ]

        date_domain = [
            '|',
            '&', ('schedule_type', '=', 'daily'), ('route_date', '=', target_date),
            '&', ('schedule_type', '=', 'weekly'), ('day_of_week', '=', weekday),
        ]

        domain = [('active', '=', True)] + assign_domain + date_domain
        if employee.company_id:
            domain = ['|', ('company_id', '=', False), ('company_id', '=', employee.company_id.id)] + domain
        return self.sudo().search(domain, order='schedule_type asc, id asc')

    @api.model
    def check_partner_in_route(self, employee, partner, target_date=None):
        """Check whether partner is in employee's route for target_date.

        Returns dict: {in_route, has_route_today, scheduled_partner_ids, warning}.
        """
        if not employee or not partner:
            return {
                'in_route': True,
                'has_route_today': False,
                'scheduled_partner_ids': [],
                'warning': None,
            }
        routes = self._matching_routes_for_employee(employee, target_date=target_date)
        if not routes:
            return {
                'in_route': True,
                'has_route_today': False,
                'scheduled_partner_ids': [],
                'warning': None,
            }
        lines = routes.mapped('line_ids')
        scheduled_partners = lines.mapped('partner_id')
        scheduled_ids = scheduled_partners.ids
        commercial_id = partner.commercial_partner_id.id
        in_route = (
            partner.id in scheduled_ids
            or commercial_id in scheduled_ids
            or any(p.commercial_partner_id.id == commercial_id for p in scheduled_partners)
        )
        warning = None
        if not in_route:
            warning = _(
                'تنبيه: العميل "%(customer)s" غير مدرج في خط السير اليومي للمندوب "%(rep)s". يمكنك المتابعة إذا لزم الأمر.',
                customer=partner.display_name,
                rep=employee.name,
            )
        return {
            'in_route': in_route,
            'has_route_today': True,
            'scheduled_partner_ids': scheduled_ids,
            'warning': warning,
        }


class RepRoutePlanLine(models.Model):
    _name = 'rep.route.plan.line'
    _description = 'Route Plan Customer Stop'
    _order = 'sequence, id'

    route_id = fields.Many2one(
        'rep.route.plan',
        string='Route Plan',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Order', default=10)
    partner_id = fields.Many2one(
        'res.partner',
        string='Customer',
        required=True,
        domain="[('customer_rank', '>', 0)]",
    )
    partner_phone = fields.Char(related='partner_id.phone', string='Phone', readonly=True)
    partner_latitude = fields.Float(related='partner_id.rep_latitude', string='Customer Lat', readonly=True)
    partner_longitude = fields.Float(related='partner_id.rep_longitude', string='Customer Lng', readonly=True)
    notes = fields.Char(string='Notes')


class RepVisitLog(models.Model):
    _name = 'rep.visit.log'
    _description = 'Representative Visit & Location Log (سجل الزيارات)'
    _order = 'visit_datetime desc, id desc'

    name = fields.Char(string='Reference', compute='_compute_name', store=True)
    employee_id = fields.Many2one(
        'hr.employee',
        string='Representative',
        required=True,
        index=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Customer',
        required=True,
        index=True,
    )
    picking_id = fields.Many2one(
        'stock.picking',
        string='Delivery Order',
        index=True,
        ondelete='set null',
    )
    sale_id = fields.Many2one(
        'sale.order',
        string='Sales Order',
        index=True,
        ondelete='set null',
    )
    visit_datetime = fields.Datetime(
        string='Visit Time',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    visit_date = fields.Date(
        string='Visit Date',
        default=fields.Date.context_today,
        required=True,
        index=True,
    )
    rep_latitude = fields.Float(string='Rep Latitude', digits=(10, 7))
    rep_longitude = fields.Float(string='Rep Longitude', digits=(10, 7))
    customer_latitude = fields.Float(string='Customer Latitude', digits=(10, 7))
    customer_longitude = fields.Float(string='Customer Longitude', digits=(10, 7))
    distance_meters = fields.Float(
        string='Distance (m)',
        compute='_compute_location_comparison',
        store=True,
        digits=(12, 1),
    )
    location_status = fields.Selection(
        selection=[
            ('matched', 'Matched (مطابق)'),
            ('far', 'Far From Customer (بعيد عن العميل)'),
            ('no_customer_loc', 'No Customer GPS (لا يوجد موقع للعميل)'),
            ('no_rep_loc', 'No Rep GPS (لا يوجد موقع للمندوب)'),
        ],
        string='Location Match',
        compute='_compute_location_comparison',
        store=True,
    )
    is_in_route = fields.Boolean(string='In Daily Route', default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        index=True,
    )
    notes = fields.Text(string='Notes')

    @api.depends('employee_id', 'partner_id', 'visit_date')
    def _compute_name(self):
        for rec in self:
            emp = rec.employee_id.name or ''
            cust = rec.partner_id.name or ''
            dt = rec.visit_date.isoformat() if rec.visit_date else ''
            rec.name = f'{emp} - {cust} ({dt})'.strip()

    @api.depends('rep_latitude', 'rep_longitude', 'customer_latitude', 'customer_longitude')
    def _compute_location_comparison(self):
        for rec in self:
            has_rep = bool(rec.rep_latitude or rec.rep_longitude)
            has_cust = bool(rec.customer_latitude or rec.customer_longitude)
            if not has_rep:
                rec.distance_meters = 0.0
                rec.location_status = 'no_rep_loc'
            elif not has_cust:
                rec.distance_meters = 0.0
                rec.location_status = 'no_customer_loc'
            else:
                dist = _haversine_meters(
                    rec.rep_latitude, rec.rep_longitude,
                    rec.customer_latitude, rec.customer_longitude,
                )
                rec.distance_meters = round(dist, 1)
                rec.location_status = 'matched' if dist <= 200.0 else 'far'

    def action_open_rep_map(self):
        self.ensure_one()
        if not (self.rep_latitude or self.rep_longitude):
            return False
        return {
            'type': 'ir.actions.act_url',
            'url': f'https://www.google.com/maps?q={self.rep_latitude},{self.rep_longitude}',
            'target': 'new',
        }

    def action_open_customer_map(self):
        self.ensure_one()
        if not (self.customer_latitude or self.customer_longitude):
            return False
        return {
            'type': 'ir.actions.act_url',
            'url': f'https://www.google.com/maps?q={self.customer_latitude},{self.customer_longitude}',
            'target': 'new',
        }


class SaleOrderRouteExt(models.Model):
    _inherit = 'sale.order'

    is_out_of_route = fields.Boolean(
        string='Out of Route (خارج خط السير)',
        default=False,
        copy=False,
        tracking=True,
    )

    @api.onchange('partner_id', 'sales_person', 'rep_employee_id')
    def _onchange_check_route_plan(self):
        RoutePlan = self.env['rep.route.plan']
        for order in self:
            emp = order.rep_employee_id or getattr(order, 'sales_person', False)
            if not emp or not order.partner_id:
                order.is_out_of_route = False
                continue
            target_date = (order.date_order or fields.Datetime.now()).date()
            check = RoutePlan.check_partner_in_route(emp, order.partner_id, target_date=target_date)
            order.is_out_of_route = not check['in_route']
            if not check['in_route'] and check['warning']:
                return {
                    'warning': {
                        'title': _('تنبيه خط السير (Out of Route)'),
                        'message': check['warning'],
                    }
                }


class StockPickingRouteExt(models.Model):
    _inherit = 'stock.picking'

    is_out_of_route = fields.Boolean(
        string='Out of Route (خارج خط السير)',
        default=False,
        copy=False,
    )
    visit_log_ids = fields.One2many(
        'rep.visit.log',
        'picking_id',
        string='Visit Logs',
        readonly=True,
    )
