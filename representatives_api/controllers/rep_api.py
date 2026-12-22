# -*- coding: utf-8 -*-
import base64
import json
import logging
import random
import time

import psycopg2
from odoo import Command, SUPERUSER_ID, fields, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

_logger = logging.getLogger(__name__)

CHEQUE_KEYWORD = 'شيك'


class RepresentativesAPIController(http.Controller):
    def _shared_app_user(self):
        """Return the configured Odoo user shared by mobile representatives."""
        param = request.env['ir.config_parameter'].sudo().search(
            [('key', '=', 'representatives_api.shared_app_user_id')], limit=1
        )
        raw_user_id = param.value if param else False
        if not raw_user_id:
            return request.env['res.users'].browse()
        try:
            user_id = int(raw_user_id)
        except (TypeError, ValueError):
            return request.env['res.users'].browse()
        return request.env['res.users'].sudo().browse(user_id).exists().filtered(
            lambda user: user.active and not user.share
        )

    def _mobile_model(self, model_name):
        """Use the shared account as record creator when one is configured."""
        model = request.env[model_name]
        user = self._shared_app_user()
        return model.with_user(user).sudo() if user else model.sudo()

    @staticmethod
    def _is_transient_db_lock(exc):
        pgcode = getattr(exc, 'pgcode', None) or getattr(getattr(exc, 'orig', None), 'pgcode', None)
        if pgcode in ('40001', '40P01', '55P03'):
            return True
        msg = str(exc).lower()
        return 'could not serialize access' in msg or 'deadlock detected' in msg

    def _run_with_concurrency_retry(self, fn, max_attempts=3):
        """Run a transactional block with savepoint + retry on PostgreSQL lock/serialization errors."""
        for attempt in range(1, max_attempts + 1):
            try:
                with request.env.cr.savepoint():
                    return fn()
            except (psycopg2.Error, Exception) as exc:
                if attempt < max_attempts and self._is_transient_db_lock(exc):
                    time.sleep(0.05 * attempt + random.uniform(0.0, 0.05))
                    continue
                raise

    @staticmethod
    def _pagination_params(default_limit=100, max_limit=500):
        try:
            limit = int(request.params.get('limit') or default_limit)
        except (TypeError, ValueError):
            limit = default_limit
        try:
            offset = int(request.params.get('offset') or 0)
        except (TypeError, ValueError):
            offset = 0
        limit = max(1, min(limit, max_limit))
        offset = max(0, offset)
        return limit, offset

    @http.route(['/api/rep/config'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_app_config(self, **kwargs):
        """Return the selected database and company branding for the mobile app."""
        company = request.env.company.sudo()
        logo = getattr(company, 'logo_web', False) or getattr(company, 'logo', False) or ''
        if isinstance(logo, bytes):
            logo = logo.decode('ascii')
        return self._json_response(data={
            'database': request.db or '',
            'company_name': company.name or '',
            'company_logo': logo,
        })

    """Employee-based REST API for the Representatives Mobile App (no Odoo res.users consumed)."""

    # ------------------------------------------------------------------
    # Core HTTP / Employee Auth / Scope Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _json_response(data=None, error=None, status=200):
        body = {'data': data, 'error': error}
        return request.make_response(
            json.dumps(body, default=str),
            headers=[
                ('Content-Type', 'application/json'),
                ('Access-Control-Allow-Origin', '*'),
                ('Access-Control-Allow-Headers', 'Content-Type, Authorization, token, X-Odoo-Database'),
                ('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS'),
            ],
            status=status,
        )

    @staticmethod
    def _parse_json():
        try:
            payload = json.loads(request.httprequest.data or '{}')
        except ValueError:
            return None
        if isinstance(payload, dict) and isinstance(payload.get('params'), dict):
            payload = payload['params']
        return payload if isinstance(payload, dict) else None

    def _extract_token(self):
        auth_header = (request.httprequest.headers.get('Authorization') or '').strip()
        if auth_header:
            if auth_header.lower().startswith('bearer '):
                return auth_header[7:].strip()
            return auth_header
        return (
            (request.httprequest.headers.get('token') or '').strip()
            or (request.params.get('token') or '').strip()
        )

    def _authenticate(self):
        token = self._extract_token()
        if not token:
            return False
        Employee = request.env['hr.employee'].sudo()
        today = fields.Date.context_today(Employee)
        emp = Employee.search([
            ('app_daily_token', '=', token),
            ('app_token_date', '=', today),
            ('active', '=', True),
        ], limit=1)
        if not emp or not emp.has_app_access():
            return False
        ctx = dict(request.env.context)
        if emp.company_id:
            ctx['allowed_company_ids'] = [emp.company_id.id]
        request.update_env(user=SUPERUSER_ID, context=ctx)
        return request.env['hr.employee'].sudo().browse(emp.id)

    @staticmethod
    def _role_key(emp):
        if emp.is_app_supervisor:
            return 'supervisor'
        if emp.is_app_rep:
            return 'representative'
        return 'none'

    @staticmethod
    def _require_permission(auth_emp, perm_field, label):
        if not bool(getattr(auth_emp.sudo(), perm_field, True)):
            return RepresentativesAPIController._json_response(
                error=f'Permission denied: {label} is disabled for this employee.',
                status=403,
            )
        return None

    def _serialize_attachments(self, model_name, res_id):
        atts = request.env['ir.attachment'].sudo().search([
            ('res_model', '=', model_name),
            ('res_id', '=', res_id),
        ], order='id desc')
        return [
            {
                'id': att.id,
                'name': att.name,
                'mimetype': att.mimetype or 'application/octet-stream',
                'file_size': att.file_size or 0,
                'url': f'/web/content/{att.id}?download=true',
            }
            for att in atts
        ]

    def _create_attachments_from_request(self, model_name, res_id, payload=None):
        """Attach files from JSON base64 (`attachment` / `attachments`) or multipart files."""
        Attachment = request.env['ir.attachment'].sudo()
        created = []

        files = getattr(request.httprequest, 'files', None)
        if files:
            for key in files:
                for f in files.getlist(key):
                    raw = f.read()
                    if not raw:
                        continue
                    att = Attachment.create({
                        'name': f.filename or 'attachment',
                        'datas': base64.b64encode(raw).decode('ascii'),
                        'mimetype': getattr(f, 'mimetype', False) or 'application/octet-stream',
                        'res_model': model_name,
                        'res_id': res_id,
                    })
                    created.append(att)

        if isinstance(payload, dict):
            items = []
            if isinstance(payload.get('attachments'), list):
                items.extend(payload['attachments'])
            if isinstance(payload.get('attachment'), dict):
                items.append(payload['attachment'])
            elif isinstance(payload.get('attachment_base64'), str) and payload.get('attachment_base64'):
                items.append({
                    'name': payload.get('attachment_name') or 'attachment.jpg',
                    'datas': payload.get('attachment_base64'),
                    'mimetype': payload.get('attachment_mimetype') or 'image/jpeg',
                })
            for item in items:
                if not isinstance(item, dict):
                    continue
                raw_b64 = (item.get('datas') or item.get('data') or item.get('base64') or '').strip()
                if not raw_b64:
                    continue
                if ',' in raw_b64 and raw_b64.startswith('data:'):
                    raw_b64 = raw_b64.split(',', 1)[1]
                att = Attachment.create({
                    'name': item.get('name') or item.get('filename') or 'attachment',
                    'datas': raw_b64,
                    'mimetype': item.get('mimetype') or 'application/octet-stream',
                    'res_model': model_name,
                    'res_id': res_id,
                })
                created.append(att)
        return created

    @staticmethod
    def _role_labels(emp):
        labels = []
        if emp.is_app_supervisor:
            labels.append('مشرف')
        if emp.is_app_rep:
            labels.append('مندوب')
        return labels

    def _scope_employee_ids(self, auth_emp):
        if auth_emp.is_app_supervisor:
            subs = request.env['hr.employee'].sudo().search([
                ('app_supervisor_id', '=', auth_emp.id),
                ('active', '=', True),
                '|',
                ('is_app_supervisor', '=', True),
                ('is_app_rep', '=', True),
            ])
            return (auth_emp | subs).ids
        return [auth_emp.id]

    def _resolve_target_employee(self, auth_emp, explicit_emp_id=None):
        raw_id = explicit_emp_id if explicit_emp_id is not None else (
            request.params.get('employee_id') or request.params.get('user_id')
        )
        if not raw_id:
            return auth_emp, None
        try:
            target = request.env['hr.employee'].sudo().browse(int(raw_id)).exists()
        except (TypeError, ValueError):
            return None, self._json_response(error='Invalid employee_id', status=400)
        if not target or not target.has_app_access():
            return None, self._json_response(error='Employee not found or mobile app access disabled', status=404)
        if target.id not in self._scope_employee_ids(auth_emp):
            return None, self._json_response(error='Forbidden', status=403)
        return target, None

    def _scope_warehouses(self, auth_emp):
        scope_ids = self._scope_employee_ids(auth_emp)
        return request.env['stock.warehouse'].sudo().search([('rep_employee_id', 'in', scope_ids)])

    def _require_rep_warehouse(self, emp):
        wh = emp.sudo().get_app_warehouse()
        if not wh:
            return None, self._json_response(
                error='No warehouse assigned to this employee.',
                status=400,
            )
        return wh, None

    def _get_customer_tag(self):
        Tag = request.env['res.partner.category'].sudo()
        tag = Tag.search([('name', 'in', ['عميل', 'Customer'])], limit=1)
        if not tag:
            tag = Tag.create({'name': 'عميل'})
        return tag

    def _get_partner_pricelist(self, partner, company):
        if partner and partner.property_product_pricelist:
            return partner.property_product_pricelist
        return request.env['product.pricelist'].sudo().search([
            ('active', '=', True),
            ('company_id', 'in', [company.id, False]),
        ], limit=1)

    def _compute_pricelist_price(self, pricelist, product, qty=1.0):
        if pricelist:
            return float(pricelist._get_product_price(product, qty or 1.0))
        return float(product.lst_price)

    def _warehouse_lot_quants(self, warehouse, product=None):
        domain = [
            ('location_id', 'child_of', warehouse.lot_stock_id.id),
            ('quantity', '>', 0),
        ]
        if product:
            domain.append(('product_id', '=', product.id))
        return request.env['stock.quant'].sudo().search(domain)

    def _product_stock_summary(self, warehouse, product):
        quants = self._warehouse_lot_quants(warehouse, product)
        qty_on_hand = sum(quants.mapped('quantity'))
        reserved = sum(quants.mapped('reserved_quantity'))
        free_qty = max(0.0, qty_on_hand - reserved)

        lots_map = {}
        for q in quants:
            if not q.lot_id:
                continue
            lot_entry = lots_map.setdefault(q.lot_id.id, {
                'lot_id': q.lot_id.id,
                'lot_name': q.lot_id.name,
                'expiration_date': q.lot_id.expiration_date.isoformat() if q.lot_id.expiration_date else None,
                'qty_available': 0.0,
                'free_qty': 0.0,
            })
            lot_entry['qty_available'] += q.quantity
            lot_entry['free_qty'] += max(0.0, q.quantity - q.reserved_quantity)

        lots = sorted(
            lots_map.values(),
            key=lambda l: (l['expiration_date'] or '9999-12-31', l['lot_name']),
        )
        return {
            'qty_available': qty_on_hand,
            'reserved_qty': reserved,
            'free_qty': free_qty,
            'availability_status': 'available' if free_qty > 0 else 'not_available',
            'lots': lots,
        }

    # ------------------------------------------------------------------
    # Serializers
    # ------------------------------------------------------------------
    def _serialize_employee_profile(self, emp, include_subordinates=False):
        emp = emp.sudo()
        wh = emp.get_app_warehouse()
        journal = emp.app_journal_id
        data = {
            'id': emp.id,
            'employee_id': emp.id,
            'name': emp.name,
            'login': emp.mobile_phone or emp.work_phone or emp.app_login or emp.work_email or '',
            'email': emp.work_email or '',
            'mobile': emp.mobile_phone or emp.work_phone or '',
            'role': self._role_key(emp),
            'roles': self._role_labels(emp),
            'is_app_supervisor': bool(emp.is_app_supervisor),
            'is_app_rep': bool(emp.is_app_rep),
            'app_role': emp.app_role or None,
            'area_name': emp.area_name or None,
            'supervisor_id': emp.app_supervisor_id.id if emp.app_supervisor_id else None,
            'supervisor_name': emp.app_supervisor_id.name if emp.app_supervisor_id else None,
            'warehouse': {
                'id': wh.id,
                'name': wh.name,
                'code': wh.code,
                'lot_stock_id': wh.lot_stock_id.id,
                'return_picking_type_id': wh.return_picking_type_id.id if wh.return_picking_type_id else None,
                'gift_picking_type_id': wh.gift_picking_type_id.id if wh.gift_picking_type_id else None,
            } if wh else None,
            'journal': self._serialize_journal(journal) if journal else None,
            'permissions': {
                'products': bool(emp.app_show_products),
                'customers': bool(emp.app_show_customers),
                'orders': bool(emp.app_show_orders),
                'deliveries': bool(emp.app_show_deliveries),
                'invoices': bool(emp.app_show_invoices),
                'payments': bool(emp.app_show_payments),
                'returns': bool(emp.app_show_returns),
                'gifts': bool(emp.app_show_gifts),
                'routes': bool(getattr(emp, 'app_show_routes', True)),
                'loans': bool(getattr(emp, 'app_show_loans', True)),
                'leaves': bool(getattr(emp, 'app_show_leaves', True)),
            },
        }
        if include_subordinates and emp.is_app_supervisor:
            subs = request.env['hr.employee'].sudo().search([
                ('id', 'in', self._scope_employee_ids(emp)),
                ('id', '!=', emp.id),
            ], order='name asc')
            data['subordinates'] = [self._serialize_employee_profile(s, include_subordinates=False) for s in subs]
        return data

    def _serialize_journal(self, journal):
        methods = []
        for line in journal.inbound_payment_method_line_ids:
            methods.append({
                'id': line.id,
                'name': line.name,
                'code': line.code,
                'is_cheque': CHEQUE_KEYWORD in (line.name or '') or 'cheque' in (line.name or '').lower() or 'check' in (line.name or '').lower(),
            })
        return {
            'id': journal.id,
            'name': journal.name,
            'code': journal.code,
            'type': journal.type,
            'payment_method_lines': methods,
        }

    def _serialize_customer(self, partner):
        pricelist = partner.property_product_pricelist
        contract_discount_pct = 0.0
        if 'customer.contract' in request.env:
            Contract = request.env['customer.contract'].sudo()
            company = partner.company_id or request.env.company
            today = fields.Date.context_today(Contract)
            contract = Contract._find_active_contract(
                partner=partner,
                company=company,
                target_date=today,
            )
            if contract and contract.state == 'running':
                active_lines = contract._get_active_invoice_discount_lines(today)
                contract_discount_pct = min(sum(active_lines.mapped('rate')), 100.0)
        return {
            'id': partner.id,
            'name': partner.name,
            'phone': partner.phone or '',
            'mobile': partner.phone or '',
            'email': partner.email or '',
            'street': partner.street or '',
            'city': partner.city or '',
            'vat': partner.vat or '',
            'customer_type': getattr(partner, 'customer_type', False) or None,
            'credit_limit': partner.credit_limit if hasattr(partner, 'credit_limit') else 0.0,
            'credit': float(getattr(partner, 'credit', 0.0) or 0.0),
            'pricelist_id': pricelist.id if pricelist else None,
            'pricelist_name': pricelist.name if pricelist else None,
            'tags': [{'id': c.id, 'name': c.name} for c in partner.category_id],
            'branches': [
                {
                    'id': b.id,
                    'name': b.name,
                    'code': b.code or '',
                    'address': b.address or '',
                    'phone': b.phone or '',
                }
                for b in getattr(partner, 'customer_branch_ids', ())
            ],
            'rep_employee_id': partner.rep_employee_id.id if partner.rep_employee_id else None,
            'rep_employee_name': partner.rep_employee_id.name if partner.rep_employee_id else None,
            'salesperson_employee_id': partner.salesperson_emp_id.id if getattr(partner, 'salesperson_emp_id', False) else (partner.rep_employee_id.id if partner.rep_employee_id else None),
            'salesperson_user_id': partner.user_id.id if partner.user_id else None,
            'contract_discount_pct': round(contract_discount_pct, 2),
            'latitude': float(getattr(partner, 'rep_latitude', 0.0) or 0.0),
            'longitude': float(getattr(partner, 'rep_longitude', 0.0) or 0.0),
            'location_updated_at': (
                partner.rep_location_updated_at.isoformat()
                if getattr(partner, 'rep_location_updated_at', False) else None
            ),
            'google_maps_url': getattr(partner, 'rep_google_maps_url', False) or None,
        }

    def _serialize_picking(self, picking):
        wh = picking.picking_type_id.warehouse_id
        moves_data = []
        for move in picking.move_ids:
            stock_info = self._product_stock_summary(wh, move.product_id) if wh else {
                'free_qty': 0.0,
                'availability_status': 'not_available',
                'lots': [],
            }
            done_lines = []
            for ml in move.move_line_ids:
                done_lines.append({
                    'move_line_id': ml.id,
                    'lot_id': ml.lot_id.id if ml.lot_id else None,
                    'lot_name': ml.lot_id.name if ml.lot_id else (ml.lot_name or ''),
                    'expiration_date': ml.lot_id.expiration_date.isoformat() if ml.lot_id and ml.lot_id.expiration_date else None,
                    'quantity': ml.quantity,
                    'picked': ml.picked,
                })
            moves_data.append({
                'move_id': move.id,
                'product_id': move.product_id.id,
                'product_name': move.product_id.display_name,
                'tracking': move.product_id.tracking or 'none',
                'demand_qty': move.product_uom_qty,
                'done_qty': move.quantity,
                'uom': move.uom_id.name,
                'warehouse_free_qty': stock_info['free_qty'],
                'availability_status': 'available' if stock_info['free_qty'] >= move.product_uom_qty else ('partial' if stock_info['free_qty'] > 0 else 'not_available'),
                'available_lots': stock_info['lots'],
                'move_lines': done_lines,
            })
        return {
            'id': picking.id,
            'name': picking.name,
            'state': picking.state,
            'picking_type_code': picking.picking_type_code,
            'picking_type_name': picking.picking_type_id.name,
            'origin': picking.origin or '',
            'sale_id': picking.sale_id.id if picking.sale_id else None,
            'partner_id': picking.partner_id.id if picking.partner_id else None,
            'partner_name': picking.partner_id.display_name if picking.partner_id else '',
            'warehouse_id': wh.id if wh else None,
            'rep_employee_id': picking.rep_employee_id.id if picking.rep_employee_id else None,
            'rep_employee_name': picking.rep_employee_id.name if picking.rep_employee_id else None,
            'scheduled_date': picking.scheduled_date.isoformat() if picking.scheduled_date else None,
            'date_done': picking.date_done.isoformat() if picking.date_done else None,
            'backorder_id': picking.backorder_id.id if picking.backorder_id else None,
            'moves': moves_data,
        }

    def _serialize_order(self, order):
        deliveries = order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        lines = []
        for line in order.order_line.filtered(lambda l: not l.display_type):
            lines.append({
                'id': line.id,
                'product_id': line.product_id.id,
                'product_name': line.product_id.display_name,
                'quantity': line.product_uom_qty,
                'qty_delivered': line.qty_delivered,
                'qty_invoiced': line.qty_invoiced,
                'price_unit': line.price_unit,
                'discount': line.discount,
                'taxes': [{'id': t.id, 'name': t.name, 'amount': t.amount} for t in line.tax_ids],
                'price_subtotal': line.price_subtotal,
                'price_tax': line.price_tax,
                'price_total': line.price_total,
            })
        rep_emp = order.rep_employee_id or getattr(order, 'sales_person', False)
        product_lines = order.order_line.filtered(lambda l: not l.display_type)
        amount_goods = sum(line.price_unit * line.product_uom_qty for line in product_lines)
        amount_discount = sum(
            line.price_unit * line.product_uom_qty * ((line.discount or 0.0) / 100.0)
            for line in product_lines
        )
        return {
            'id': order.id,
            'name': order.name,
            'state': order.state,
            'delivery_status': order.delivery_status,
            'invoice_status': order.invoice_status,
            'date_order': order.date_order.isoformat() if order.date_order else None,
            'partner_id': order.partner_id.id,
            'partner_name': order.partner_id.display_name,
            'pricelist_id': order.pricelist_id.id if order.pricelist_id else None,
            'customer_branch_id': order.customer_branch_id.id if getattr(order, 'customer_branch_id', False) else None,
            'customer_branch_name': order.customer_branch_id.display_name if getattr(order, 'customer_branch_id', False) else None,
            'warehouse_id': order.warehouse_id.id if order.warehouse_id else None,
            'rep_employee_id': rep_emp.id if rep_emp else None,
            'rep_employee_name': rep_emp.name if rep_emp else None,
            'salesperson_user_id': order.user_id.id if order.user_id else None,
            'salesperson_employee_id': order.sales_person.id if getattr(order, 'sales_person', False) else (rep_emp.id if rep_emp else None),
            'amount_goods': round(amount_goods, 2),
            'amount_discount': round(amount_discount, 2),
            'amount_untaxed': order.amount_untaxed,
            'amount_tax': order.amount_tax,
            'amount_total': order.amount_total,
            'lines': lines,
            'deliveries': [
                {
                    'id': p.id,
                    'name': p.name,
                    'state': p.state,
                    'scheduled_date': p.scheduled_date.isoformat() if p.scheduled_date else None,
                }
                for p in deliveries
            ],
            'invoices': [
                {'id': inv.id, 'name': inv.name, 'state': inv.state, 'payment_state': inv.payment_state, 'amount_total': inv.amount_total}
                for inv in order.invoice_ids
            ],
        }

    def _serialize_invoice(self, inv):
        lines = []
        for line in inv.invoice_line_ids.filtered(lambda l: l.display_type == 'product'):
            lines.append({
                'id': line.id,
                'product_id': line.product_id.id,
                'product_name': line.product_id.display_name,
                'quantity': line.quantity,
                'price_unit': line.price_unit,
                'taxes': [{'id': t.id, 'name': t.name, 'amount': t.amount} for t in line.tax_ids],
                'price_subtotal': line.price_subtotal,
                'price_total': line.price_total,
            })
        return {
            'id': inv.id,
            'name': inv.name,
            'move_type': inv.move_type,
            'state': inv.state,
            'payment_state': inv.payment_state,
            'partner_id': inv.partner_id.id,
            'partner_name': inv.partner_id.display_name,
            'rep_employee_id': inv.rep_employee_id.id if inv.rep_employee_id else None,
            'rep_employee_name': inv.rep_employee_id.name if inv.rep_employee_id else None,
            'salesperson_employee_id': inv.salesperson_emp_id.id if getattr(inv, 'salesperson_emp_id', False) else (inv.rep_employee_id.id if inv.rep_employee_id else None),
            'invoice_date': inv.invoice_date.isoformat() if inv.invoice_date else None,
            'invoice_origin': inv.invoice_origin or '',
            'reversed_entry_id': inv.reversed_entry_id.id if inv.reversed_entry_id else None,
            'amount_untaxed': inv.amount_untaxed,
            'amount_tax': inv.amount_tax,
            'amount_total': inv.amount_total,
            'amount_residual': inv.amount_residual,
            'narration': inv.narration or '',
            'lines': lines,
        }

    def _serialize_payment(self, p):
        due_date_val = getattr(p, 'due_date', False)
        date_val = getattr(p, 'date', False)
        memo_val = getattr(p, 'memo', False) or getattr(p, 'ref', False) or ''
        return {
            'id': p.id,
            'name': p.name or '',
            'state': p.state or 'draft',
            'partner_id': p.partner_id.id if p.partner_id else None,
            'partner_name': p.partner_id.display_name if p.partner_id else '',
            'rep_employee_id': p.rep_employee_id.id if p.rep_employee_id else None,
            'rep_employee_name': p.rep_employee_id.name if p.rep_employee_id else None,
            'amount': float(p.amount or 0.0),
            'date': date_val.isoformat() if hasattr(date_val, 'isoformat') else (str(date_val) if date_val else None),
            'memo': memo_val,
            'journal_id': p.journal_id.id if p.journal_id else None,
            'journal_name': p.journal_id.name if p.journal_id else '',
            'payment_method_line_id': p.payment_method_line_id.id if p.payment_method_line_id else None,
            'payment_method_name': p.payment_method_line_id.name if p.payment_method_line_id else '',
            'is_cheque': bool(getattr(p, 'is_cheque', False)),
            'check_info': bool(getattr(p, 'check_info', False)),
            'due_date': due_date_val.isoformat() if hasattr(due_date_val, 'isoformat') else (str(due_date_val) if due_date_val else None),
            'check_number_info': getattr(p, 'check_number_info', '') or '',
            'bank_name': getattr(p, 'bank_name', '') or '',
            'attachments': self._serialize_attachments('account.payment', p.id),
        }

    def _order_in_scope(self, order, scope_emp_ids):
        if order.rep_employee_id and order.rep_employee_id.id in scope_emp_ids:
            return True
        if getattr(order, 'sales_person', False) and order.sales_person.id in scope_emp_ids:
            return True
        return False

    # ------------------------------------------------------------------
    # 1. Authentication & Profile (hr.employee only, no res.users)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/login'], type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_login(self, **kwargs):
        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        identifier = (
            payload.get('login')
            or payload.get('email_or_mobile')
            or payload.get('username')
            or ''
        ).strip()
        password = payload.get('password') or ''
        if not identifier or not password:
            return self._json_response(error='Missing login or password', status=400)

        Employee = request.env['hr.employee'].sudo()
        emp = Employee.search([
            ('active', '=', True),
            ('app_login', '=', identifier),
        ], limit=1)
        if not emp:
            emp = Employee.search([
                ('active', '=', True),
                '|', '|',
                ('work_email', '=', identifier),
                ('mobile_phone', '=', identifier),
                ('work_phone', '=', identifier),
            ], order='is_app_supervisor desc, is_app_rep desc, id asc', limit=1)

        if not emp:
            return self._json_response(error='Invalid credentials', status=401)
        if not emp.has_app_access():
            return self._json_response(
                error='Employee does not have mobile app access (enable App Supervisor or App Representative).',
                status=403,
            )
        if not emp.verify_app_password(password):
            return self._json_response(error='Invalid credentials', status=401)
        if not self._shared_app_user():
            return self._json_response(
                error='Shared Mobile App User is not configured. Configure it in Settings before mobile app login.',
                status=503,
            )

        token = self._run_with_concurrency_retry(emp.generate_app_daily_token)
        profile = self._serialize_employee_profile(emp, include_subordinates=True)
        return self._json_response(data={'token': token, 'profile': profile})

    @http.route(['/api/rep/me'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_me(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        profile = self._serialize_employee_profile(auth_emp, include_subordinates=True)
        return self._json_response(data=profile)

    # ------------------------------------------------------------------
    # 2. Products & Representative Warehouse Stock / Lots
    # ------------------------------------------------------------------
    @http.route(['/api/rep/products'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_products(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_products', 'Products')
        if perm_err:
            return perm_err

        target_emp, err = self._resolve_target_employee(auth_emp)
        if err:
            return err
        wh, err = self._require_rep_warehouse(target_emp)
        if err:
            return err

        partner = None
        partner_id = request.params.get('partner_id')
        if partner_id:
            try:
                partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
            except (TypeError, ValueError):
                return self._json_response(error='Invalid partner_id', status=400)

        pricelist = False
        pricelist_id = request.params.get('pricelist_id')
        if pricelist_id:
            try:
                pricelist = request.env['product.pricelist'].sudo().browse(int(pricelist_id)).exists()
            except (TypeError, ValueError):
                return self._json_response(error='Invalid pricelist_id', status=400)
        if not pricelist:
            pricelist = self._get_partner_pricelist(partner, wh.company_id)

        products = request.env['product.product'].sudo().search([
            ('sale_ok', '=', True),
            ('active', '=', True),
            ('type', '=', 'consu'),
        ], order='name asc')
        data = []
        for prod in products:
            stock_info = self._product_stock_summary(wh, prod)
            taxes = prod.taxes_id.filtered(lambda t: t.type_tax_use == 'sale' and t.company_id == wh.company_id)
            data.append({
                'id': prod.id,
                'name': prod.display_name,
                'default_code': prod.default_code or '',
                'barcode': prod.barcode or '',
                'uom': prod.uom_id.name,
                'tracking': prod.tracking or 'none',
                'unit_price': self._compute_pricelist_price(pricelist, prod, 1.0),
                'pricelist_id': pricelist.id if pricelist else None,
                'taxes': [{'id': t.id, 'name': t.name, 'amount': t.amount} for t in taxes],
                'warehouse_id': wh.id,
                **stock_info,
            })
        return self._json_response(data=data)

    @http.route(['/api/rep/pricelists'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_pricelists(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        company = auth_emp.company_id or request.env.company
        Pricelist = request.env['product.pricelist'].sudo()
        partner_id = kwargs.get('partner_id')
        has_is_offer = 'is_offer' in Pricelist._fields
        domain = [
            ('active', '=', True),
            ('company_id', 'in', [company.id, False]),
        ]
        if partner_id:
            partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
            default_pl = self._get_partner_pricelist(partner, company) if partner else Pricelist
            allowed_ids = set(default_pl.ids)
            if has_is_offer:
                offer_pls = Pricelist.search(domain + [('is_offer', '=', True)])
                allowed_ids.update(offer_pls.ids)
            pricelists = Pricelist.browse(list(allowed_ids)).exists().sorted(lambda p: (p.sequence, p.id))
        else:
            pricelists = Pricelist.search(domain, order='sequence asc, id asc')
        return self._json_response(data=[
            {
                'id': p.id,
                'name': p.name,
                'currency': p.currency_id.name if p.currency_id else 'EGP',
                'is_offer': bool(getattr(p, 'is_offer', False)),
            }
            for p in pricelists
        ])

    # ------------------------------------------------------------------
    # 3. Customers (2-Way Sync with Tag + Pricelist + Readonly Rep Stamp)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/customers', '/api/rep/customers/<int:partner_id>'],
                type='http', auth='public', methods=['GET', 'POST', 'PUT'], csrf=False, cors='*')
    def rep_customers(self, partner_id=None, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_customers', 'Customers')
        if perm_err:
            return perm_err

        Partner = self._mobile_model('res.partner')
        customer_tag = self._get_customer_tag()

        if request.httprequest.method == 'GET':
            if partner_id:
                partner = Partner.browse(partner_id).exists()
                if not partner:
                    return self._json_response(error='Customer not found', status=404)
                return self._json_response(data=self._serialize_customer(partner))
            domain = [
                '|',
                ('customer_rank', '>', 0),
                ('category_id', 'in', [customer_tag.id]),
            ]
            if request.params.get('employee_id') or request.params.get('user_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = ['&', ('rep_employee_id', '=', target_emp.id)] + domain
            partners = Partner.search(domain, order='name asc')
            return self._json_response(data=[self._serialize_customer(p) for p in partners])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        if request.httprequest.method == 'POST':
            name = (payload.get('name') or '').strip()
            if not name:
                return self._json_response(error='Missing customer name', status=400)
            vals = {
                'name': name,
                'phone': payload.get('phone') or payload.get('mobile') or False,
                'email': payload.get('email') or False,
                'street': payload.get('street') or payload.get('address') or False,
                'city': payload.get('city') or False,
                'vat': payload.get('vat') or False,
                'customer_rank': 1,
                'user_id': self._shared_app_user().id or False,
                'rep_employee_id': auth_emp.id,
                'salesperson_emp_id': auth_emp.id if auth_emp.is_salesperson_member else False,
                'category_id': [Command.link(customer_tag.id)],
            }
            if payload.get('pricelist_id'):
                vals['property_product_pricelist'] = int(payload['pricelist_id'])
            if payload.get('latitude') is not None and payload.get('longitude') is not None:
                vals['rep_latitude'] = float(payload['latitude'])
                vals['rep_longitude'] = float(payload['longitude'])
                vals['rep_location_updated_at'] = fields.Datetime.now()
                vals['rep_location_updated_by'] = auth_emp.id
            try:
                partner = Partner.create(vals)
            except (ValidationError, UserError) as exc:
                return self._json_response(error=str(exc), status=422)
            except Exception as exc:
                _logger.exception('Unexpected error creating customer')
                return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)
            return self._json_response(data=self._serialize_customer(partner), status=201)

        partner = Partner.browse(partner_id).exists() if partner_id else None
        if not partner:
            return self._json_response(error='Customer not found', status=404)
        vals = {}
        for field_name in ('name', 'phone', 'email', 'street', 'city', 'vat'):
            if field_name in payload:
                vals[field_name] = payload.get(field_name) or False
        if 'mobile' in payload and 'phone' not in vals:
            vals['phone'] = payload.get('mobile') or False
        if 'address' in payload and 'street' not in vals:
            vals['street'] = payload.get('address') or False
        if payload.get('pricelist_id'):
            vals['property_product_pricelist'] = int(payload['pricelist_id'])
        if customer_tag not in partner.category_id:
            vals['category_id'] = [Command.link(customer_tag.id)]
        if not partner.rep_employee_id:
            vals['rep_employee_id'] = auth_emp.id
        if payload.get('latitude') is not None and payload.get('longitude') is not None:
            vals['rep_latitude'] = float(payload['latitude'])
            vals['rep_longitude'] = float(payload['longitude'])
            vals['rep_location_updated_at'] = fields.Datetime.now()
            vals['rep_location_updated_by'] = auth_emp.id
        if vals:
            try:
                partner.write(vals)
            except (ValidationError, UserError) as exc:
                return self._json_response(error=str(exc), status=422)
            except Exception as exc:
                _logger.exception('Unexpected error updating customer %s', partner_id)
                return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)
        return self._json_response(data=self._serialize_customer(partner))

    @http.route(['/api/rep/customers/<int:partner_id>/location'],
                type='http', auth='public', methods=['POST', 'PUT'], csrf=False, cors='*')
    def rep_customer_location(self, partner_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_customers', 'Customers')
        if perm_err:
            return perm_err
        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        lat = payload.get('latitude')
        lng = payload.get('longitude')
        if lat is None or lng is None:
            return self._json_response(error='Missing latitude or longitude', status=400)
        partner = self._mobile_model('res.partner').browse(partner_id).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)
        partner.sudo().write({
            'rep_latitude': float(lat),
            'rep_longitude': float(lng),
            'rep_location_updated_at': fields.Datetime.now(),
            'rep_location_updated_by': auth_emp.id,
        })
        return self._json_response(data=self._serialize_customer(partner))

    @http.route(['/api/rep/customers/nearby'],
                type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_customers_nearby(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_customers', 'Customers')
        if perm_err:
            return perm_err
        try:
            lat = float(request.params.get('latitude'))
            lng = float(request.params.get('longitude'))
        except (TypeError, ValueError):
            return self._json_response(error='Missing or invalid latitude/longitude', status=400)

        radius_km = None
        if request.params.get('radius_km'):
            try:
                radius_km = float(request.params['radius_km'])
            except (TypeError, ValueError):
                radius_km = None

        from ..models.rep_route import _haversine_meters

        Partner = self._mobile_model('res.partner')
        customer_tag = self._get_customer_tag()
        domain = [
            '&',
            '|', ('customer_rank', '>', 0), ('category_id', 'in', [customer_tag.id]),
            '|', ('rep_latitude', '!=', 0.0), ('rep_longitude', '!=', 0.0),
        ]
        if request.params.get('employee_id') or request.params.get('user_id'):
            target_emp, err = self._resolve_target_employee(auth_emp)
            if err:
                return err
            domain = ['&', ('rep_employee_id', '=', target_emp.id)] + domain

        partners = Partner.search(domain)
        nearby = []
        for p in partners:
            dist_m = _haversine_meters(lat, lng, p.rep_latitude, p.rep_longitude)
            if radius_km is not None and (dist_m / 1000.0) > radius_km:
                continue
            item = self._serialize_customer(p)
            item['distance_meters'] = round(dist_m, 1)
            item['distance_km'] = round(dist_m / 1000.0, 2)
            nearby.append(item)

        nearby.sort(key=lambda x: x['distance_meters'])
        limit, offset = self._pagination_params(default_limit=100, max_limit=500)
        return self._json_response(data=nearby[offset:offset + limit])

    # ------------------------------------------------------------------
    # 4. Sale Orders (Pricelist-Enforced, Direct Confirm, Readonly Rep Stamp)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/orders', '/api/rep/orders/<int:order_id>'],
                type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_orders(self, order_id=None, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_orders', 'Sales Orders')
        if perm_err:
            return perm_err

        SaleOrder = self._mobile_model('sale.order')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            if order_id:
                order = SaleOrder.browse(order_id).exists()
                if not order:
                    return self._json_response(error='Sale order not found', status=404)
                if not self._order_in_scope(order, scope_emp_ids):
                    return self._json_response(error='Forbidden', status=403)
                return self._json_response(data=self._serialize_order(order))

            if request.params.get('employee_id') or request.params.get('user_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                target_ids = [target_emp.id]
            else:
                target_ids = scope_emp_ids

            if 'sales_person' in SaleOrder._fields:
                domain = ['|', ('rep_employee_id', 'in', target_ids), ('sales_person', 'in', target_ids)]
            else:
                domain = [('rep_employee_id', 'in', target_ids)]
            limit, offset = self._pagination_params()
            orders = SaleOrder.search(domain, order='date_order desc, id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_order(o) for o in orders])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        partner_id = payload.get('partner_id') or payload.get('customer_id')
        lines_payload = payload.get('lines') or payload.get('products') or []
        if not partner_id or not lines_payload:
            return self._json_response(error='Missing partner_id or lines', status=400)

        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)
        target_emp, err = self._resolve_target_employee(
            auth_emp, explicit_emp_id=payload.get('employee_id')
        )
        if err:
            return err
        wh, err = self._require_rep_warehouse(target_emp)
        if err:
            return err

        ref_key = (payload.get('idempotency_key') or payload.get('client_order_ref') or '').strip()
        if ref_key:
            existing = SaleOrder.search([
                ('client_order_ref', '=', ref_key),
                ('company_id', '=', wh.company_id.id),
            ], limit=1)
            if existing:
                return self._json_response(data=self._serialize_order(existing), status=200)

        default_pricelist = self._get_partner_pricelist(partner, wh.company_id)
        pricelist = default_pricelist
        if payload.get('pricelist_id'):
            try:
                req_pl = request.env['product.pricelist'].sudo().browse(int(payload['pricelist_id'])).exists()
            except (TypeError, ValueError):
                return self._json_response(error='Invalid pricelist_id', status=400)
            if req_pl and (
                req_pl == default_pricelist
                or bool(getattr(req_pl, 'is_offer', False))
            ):
                pricelist = req_pl
        SaleOrderLine = request.env['sale.order.line'].sudo()
        uom_field = 'product_uom_id' if 'product_uom_id' in SaleOrderLine._fields else 'product_uom'

        order_lines = []
        for item in lines_payload:
            prod_id = item.get('product_id')
            qty = float(item.get('quantity') or item.get('qty') or 0.0)
            if not prod_id or qty <= 0:
                return self._json_response(error='Each line requires product_id and quantity > 0', status=400)
            product = request.env['product.product'].sudo().browse(int(prod_id)).exists()
            if not product:
                return self._json_response(error=f'Product {prod_id} not found', status=404)
            order_lines.append(Command.create({
                'product_id': product.id,
                'product_uom_qty': qty,
                uom_field: product.uom_id.id,
            }))

        order_vals = {
            'partner_id': partner.id,
            'pricelist_id': pricelist.id if pricelist else False,
            'warehouse_id': wh.id,
            'company_id': wh.company_id.id,
            'user_id': self._shared_app_user().id or False,
            'rep_employee_id': target_emp.id,
            'order_line': order_lines,
        }
        if ref_key:
            order_vals['client_order_ref'] = ref_key
        requested_branch_id = payload.get('customer_branch_id') or payload.get('branch_id')
        if requested_branch_id and 'customer_branch_id' in SaleOrder._fields:
            try:
                req_branch_id = int(requested_branch_id)
            except (TypeError, ValueError):
                return self._json_response(error='Invalid branch_id', status=400)
            allowed_branches = getattr(partner, 'customer_branch_ids', request.env['customer.branch'])
            if req_branch_id not in allowed_branches.ids:
                return self._json_response(error='Branch does not belong to this customer', status=400)
            order_vals['customer_branch_id'] = req_branch_id
        commitment_date = payload.get('commitment_date') or payload.get('delivery_date')
        if commitment_date:
            order_vals['commitment_date'] = commitment_date
        if 'sales_person' in SaleOrder._fields and (not target_emp.company_id or target_emp.company_id == wh.company_id):
            order_vals['sales_person'] = target_emp.id
        work_contact = getattr(target_emp, 'work_contact_id', False)
        if work_contact and 'sales_person_id' in SaleOrder._fields and (not work_contact.company_id or work_contact.company_id == wh.company_id):
            order_vals['sales_person_id'] = work_contact.id

        route_check = request.env['rep.route.plan'].sudo().check_partner_in_route(target_emp, partner)
        order_vals['is_out_of_route'] = not route_check['in_route']

        try:
            def _create_order():
                created = SaleOrder.with_company(wh.company_id).sudo().create(order_vals)
                if payload.get('confirm', True):
                    created.action_confirm()
                    if created.picking_ids and order_vals['is_out_of_route']:
                        created.picking_ids.sudo().write({'is_out_of_route': True})
                return created

            order = self._run_with_concurrency_retry(_create_order)
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating/confirming sale order on DB %s', request.db)
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        order_data = self._serialize_order(order)
        order_data['is_out_of_route'] = bool(order.is_out_of_route)
        order_data['route_warning'] = route_check['warning']
        return self._json_response(data=order_data, status=201)

    @http.route(['/api/rep/orders/<int:order_id>/confirm'], type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_order_confirm(self, order_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_orders', 'Sales Orders')
        if perm_err:
            return perm_err
        order = self._mobile_model('sale.order').browse(order_id).exists()
        if not order:
            return self._json_response(error='Sale order not found', status=404)
        if not self._order_in_scope(order, self._scope_employee_ids(auth_emp)):
            return self._json_response(error='Forbidden', status=403)
        if order.invoice_ids or order.invoice_status == 'invoiced':
            return self._json_response(error='تم إنشاء فاتورة لهذا الأمر بالفعل', status=422)
        try:
            with request.env.cr.savepoint():
                if not order.rep_employee_id:
                    order.sudo().write({'rep_employee_id': auth_emp.id})
                order.action_confirm()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error confirming sale order %s', order_id)
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)
        return self._json_response(data=self._serialize_order(order))

    # ------------------------------------------------------------------
    # 5. Deliveries, Lots/Expiry & Backorder Handling
    # ------------------------------------------------------------------
    @http.route(['/api/rep/deliveries', '/api/rep/deliveries/<int:picking_id>'],
                type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_deliveries(self, picking_id=None, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_deliveries', 'Deliveries')
        if perm_err:
            return perm_err

        Picking = self._mobile_model('stock.picking')
        scope_wh_ids = self._scope_warehouses(auth_emp).ids
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if picking_id:
            picking = Picking.browse(picking_id).exists()
            if not picking or picking.picking_type_code != 'outgoing':
                return self._json_response(error='Delivery not found', status=404)
            in_wh = picking.picking_type_id.warehouse_id.id in scope_wh_ids
            in_emp = picking.rep_employee_id.id in scope_emp_ids if picking.rep_employee_id else False
            if not (in_wh or in_emp):
                return self._json_response(error='Forbidden', status=403)
            return self._json_response(data=self._serialize_picking(picking))

        domain = [('picking_type_code', '=', 'outgoing')]
        if request.params.get('employee_id') or request.params.get('user_id'):
            target_emp, err = self._resolve_target_employee(auth_emp)
            if err:
                return err
            target_wh, err = self._require_rep_warehouse(target_emp)
            if err:
                return err
            domain.append(('picking_type_id.warehouse_id', '=', target_wh.id))
        elif auth_emp.is_app_supervisor:
            if scope_wh_ids:
                domain += ['|', ('picking_type_id.warehouse_id', 'in', scope_wh_ids), ('rep_employee_id', 'in', scope_emp_ids)]
            else:
                domain.append(('rep_employee_id', 'in', scope_emp_ids))
        else:
            wh, err = self._require_rep_warehouse(auth_emp)
            if err:
                return err
            domain.append(('picking_type_id.warehouse_id', '=', wh.id))

        if request.params.get('sale_id'):
            domain.append(('sale_id', '=', int(request.params['sale_id'])))
        if request.params.get('state'):
            domain.append(('state', '=', request.params['state']))
        limit, offset = self._pagination_params()
        pickings = Picking.search(domain, order='id desc', limit=limit, offset=offset)
        return self._json_response(data=[self._serialize_picking(p) for p in pickings])

    @http.route(['/api/rep/deliveries/<int:picking_id>/validate'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_delivery_validate(self, picking_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_deliveries', 'Deliveries')
        if perm_err:
            return perm_err
        scope_wh_ids = self._scope_warehouses(auth_emp).ids
        if not auth_emp.is_app_supervisor:
            wh, err = self._require_rep_warehouse(auth_emp)
            if err:
                return err
            allowed_wh_ids = [wh.id]
        else:
            allowed_wh_ids = scope_wh_ids

        picking = self._mobile_model('stock.picking').browse(picking_id).exists()
        if not picking or picking.picking_type_code != 'outgoing':
            return self._json_response(error='Delivery not found', status=404)
        if picking.picking_type_id.warehouse_id.id not in allowed_wh_ids:
            return self._json_response(error='Forbidden', status=403)
        if picking.state in ('done', 'cancel'):
            return self._json_response(error=f'Delivery is already {picking.state}', status=400)

        payload = self._parse_json() or {}
        lines_payload = payload.get('lines') or []
        backorder_action = (payload.get('backorder_action') or 'ask').strip().lower()
        if backorder_action not in ('ask', 'create', 'cancel'):
            return self._json_response(error='Invalid backorder_action (use ask, create, or cancel)', status=400)

        if lines_payload:
            for item in lines_payload:
                move = None
                if item.get('move_id'):
                    move = picking.move_ids.filtered(lambda m: m.id == int(item['move_id']))[:1]
                elif item.get('product_id'):
                    move = picking.move_ids.filtered(lambda m: m.product_id.id == int(item['product_id']))[:1]
                if not move:
                    return self._json_response(error='Move not found on delivery', status=404)

                qty = float(item.get('quantity') or 0.0)
                lot_id = item.get('lot_id')
                if move.product_id.tracking in ('lot', 'serial') and qty > 0 and not lot_id:
                    return self._json_response(
                        error=f'lot_id is required for tracked product {move.product_id.display_name}',
                        status=400,
                    )
                move.move_line_ids.unlink()
                if qty > 0:
                    ml_vals = {
                        'picking_id': picking.id,
                        'move_id': move.id,
                        'product_id': move.product_id.id,
                        'uom_id': move.uom_id.id,
                        'location_id': move.location_id.id,
                        'location_dest_id': move.location_dest_id.id,
                        'quantity': qty,
                        'picked': True,
                    }
                    if lot_id:
                        ml_vals['lot_id'] = int(lot_id)
                    self._mobile_model('stock.move.line').create(ml_vals)
        else:
            for move in picking.move_ids:
                if move.move_line_ids:
                    move.move_line_ids.write({'picked': True})

        try:
            with request.env.cr.savepoint():
                picking.sudo().write({'rep_employee_id': auth_emp.id})
                ctx = {'skip_sms': True}
                if backorder_action == 'create':
                    ctx['skip_backorder'] = True
                elif backorder_action == 'cancel':
                    ctx['skip_backorder'] = True
                    ctx['picking_ids_not_to_backorder'] = picking.ids
                res = picking.with_context(**ctx).button_validate()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error validating delivery %s', picking_id)
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        if isinstance(res, dict) and res.get('res_model') == 'stock.backorder.confirmation':
            return self._json_response(data={
                'requires_backorder': True,
                'available_actions': ['create', 'cancel'],
                'message': 'Delivered quantity is less than demand. Choose create or cancel backorder.',
                'delivery': self._serialize_picking(picking),
            })

        if isinstance(res, dict) and res.get('res_model'):
            return self._json_response(
                error=f"Validation paused on wizard {res.get('res_model')}",
                status=422,
            )

        backorders = request.env['stock.picking'].sudo().search([('backorder_id', '=', picking.id)])
        for bo in backorders:
            if not bo.rep_employee_id:
                bo.sudo().write({'rep_employee_id': auth_emp.id})

        visit_log = None
        if picking.partner_id:
            rep_lat = payload.get('latitude')
            rep_lng = payload.get('longitude')
            route_check = request.env['rep.route.plan'].sudo().check_partner_in_route(auth_emp, picking.partner_id)
            visit_log = request.env['rep.visit.log'].sudo().create({
                'employee_id': auth_emp.id,
                'partner_id': picking.partner_id.id,
                'picking_id': picking.id,
                'sale_id': picking.sale_id.id if picking.sale_id else False,
                'rep_latitude': float(rep_lat) if rep_lat is not None else 0.0,
                'rep_longitude': float(rep_lng) if rep_lng is not None else 0.0,
                'customer_latitude': float(getattr(picking.partner_id, 'rep_latitude', 0.0) or 0.0),
                'customer_longitude': float(getattr(picking.partner_id, 'rep_longitude', 0.0) or 0.0),
                'is_in_route': bool(route_check['in_route']),
                'company_id': picking.company_id.id,
            })

        return self._json_response(data={
            'requires_backorder': False,
            'delivery': self._serialize_picking(picking),
            'backorder_ids': backorders.ids,
            'sale_delivery_status': picking.sale_id.delivery_status if picking.sale_id else None,
            'visit_id': visit_log.id if visit_log else None,
            'location_status': visit_log.location_status if visit_log else None,
            'distance_meters': visit_log.distance_meters if visit_log else None,
        })

    # ------------------------------------------------------------------
    # 6. Invoices (Linked via sale.order._create_invoices + Readonly Rep Stamp)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/orders/<int:order_id>/create_invoice'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_order_create_invoice(self, order_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_invoices', 'Invoices')
        if perm_err:
            return perm_err
        order = self._mobile_model('sale.order').browse(order_id).exists()
        if not order:
            return self._json_response(error='Sale order not found', status=404)
        if not self._order_in_scope(order, self._scope_employee_ids(auth_emp)):
            return self._json_response(error='Forbidden', status=403)
        if order.invoice_ids or order.invoice_status == 'invoiced':
            return self._json_response(error='تم إنشاء فاتورة لهذا الأمر بالفعل', status=422)

        payload = self._parse_json() or {}
        try:
            with request.env.cr.savepoint():
                invoices = order._create_invoices()
                rep_emp_id = order.rep_employee_id.id or auth_emp.id
                invoices.sudo().write({
                    'rep_employee_id': rep_emp_id,
                    'invoice_user_id': self._shared_app_user().id or False,
                })
                if payload.get('post'):
                    invoices.action_post()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating invoice for order %s', order_id)
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data={
            'invoices': [self._serialize_invoice(inv) for inv in invoices],
            'invoice_status': order.invoice_status,
            'delivery_status': order.delivery_status,
        }, status=201)

    @http.route(['/api/rep/invoices', '/api/rep/invoices/<int:invoice_id>'],
                type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_invoices(self, invoice_id=None, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_invoices', 'Invoices')
        if perm_err:
            return perm_err

        Move = self._mobile_model('account.move')
        scope_emp_ids = self._scope_employee_ids(auth_emp)
        if invoice_id:
            inv = Move.browse(invoice_id).exists()
            if not inv or inv.move_type != 'out_invoice':
                return self._json_response(error='Invoice not found', status=404)
            if not inv.rep_employee_id or inv.rep_employee_id.id not in scope_emp_ids:
                return self._json_response(error='Forbidden', status=403)
            return self._json_response(data=self._serialize_invoice(inv))

        domain = [('move_type', '=', 'out_invoice')]
        if request.params.get('employee_id') or request.params.get('user_id'):
            target_emp, err = self._resolve_target_employee(auth_emp)
            if err:
                return err
            domain.append(('rep_employee_id', '=', target_emp.id))
        else:
            domain.append(('rep_employee_id', 'in', scope_emp_ids))
        limit, offset = self._pagination_params()
        invoices = Move.search(domain, order='invoice_date desc, id desc', limit=limit, offset=offset)
        return self._json_response(data=[self._serialize_invoice(inv) for inv in invoices])

    # ------------------------------------------------------------------
    # 7. Customer Payments & Cheques
    # ------------------------------------------------------------------
    @http.route(['/api/rep/payment-config'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_payment_config(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_payments', 'Payments')
        if perm_err:
            return perm_err
        journal = auth_emp.sudo().app_journal_id
        if not journal:
            return self._json_response(error='No payment journal assigned to this employee.', status=400)
        return self._json_response(data=self._serialize_journal(journal))

    @http.route(['/api/rep/payments'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_payments(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_payments', 'Payments')
        if perm_err:
            return perm_err

        Payment = self._mobile_model('account.payment')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('partner_type', '=', 'customer')]
            if request.params.get('employee_id') or request.params.get('user_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain.append(('rep_employee_id', '=', target_emp.id))
            else:
                domain.append(('rep_employee_id', 'in', scope_emp_ids))
            limit, offset = self._pagination_params()
            payments = Payment.search(domain, order='date desc, id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_payment(p) for p in payments])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        journal = auth_emp.sudo().app_journal_id
        if not journal:
            return self._json_response(error='No payment journal assigned to this employee.', status=400)

        partner_id = payload.get('partner_id') or payload.get('customer_id')
        amount = payload.get('amount')
        if not partner_id or not amount:
            return self._json_response(error='Missing partner_id or amount', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)

        is_cheque = bool(payload.get('is_cheque') or payload.get('check_info'))
        payment_vals = {
            'payment_type': 'inbound',
            'partner_type': 'customer',
            'partner_id': partner.id,
            'amount': float(amount),
            'journal_id': journal.id,
            'company_id': journal.company_id.id,
            'date': payload.get('date') or fields.Date.context_today(auth_emp),
            'memo': payload.get('memo') or '',
            'is_cheque': is_cheque,
            'check_info': is_cheque,
            'rep_employee_id': auth_emp.id,
        }
        if payload.get('payment_method_line_id'):
            payment_vals['payment_method_line_id'] = int(payload['payment_method_line_id'])
        elif is_cheque:
            cheque_line = journal.inbound_payment_method_line_ids.filtered(
                lambda l: CHEQUE_KEYWORD in (l.name or '') or 'cheque' in (l.name or '').lower() or 'check' in (l.name or '').lower()
            )[:1]
            if cheque_line:
                payment_vals['payment_method_line_id'] = cheque_line.id

        if is_cheque:
            if payload.get('due_date'):
                payment_vals['due_date'] = payload['due_date']
            if payload.get('check_number_info'):
                payment_vals['check_number_info'] = payload['check_number_info']
            if payload.get('bank_name'):
                payment_vals['bank_name'] = payload['bank_name']

        try:
            with request.env.cr.savepoint():
                payment = Payment.with_company(journal.company_id).sudo().create(payment_vals)
                payment.action_post()
                self._create_attachments_from_request('account.payment', payment.id, payload=payload)
                if payload.get('invoice_id'):
                    inv = self._mobile_model('account.move').browse(int(payload['invoice_id'])).exists()
                    if not inv:
                        return self._json_response(error='Invoice not found', status=404)
                    pay_lines = payment.move_id.line_ids.filtered(
                        lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable') and not l.reconciled
                    )
                    inv_lines = inv.line_ids.filtered(
                        lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable') and not l.reconciled
                    )
                    if pay_lines and inv_lines:
                        (pay_lines + inv_lines).reconcile()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error recording payment')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data={
            'id': payment.id,
            'name': payment.name,
            'state': payment.state,
            'journal_id': payment.journal_id.id,
            'journal_name': payment.journal_id.name,
            'rep_employee_id': payment.rep_employee_id.id if payment.rep_employee_id else None,
            'rep_employee_name': payment.rep_employee_id.name if payment.rep_employee_id else None,
            'amount': payment.amount,
            'is_cheque': payment.is_cheque,
            'attachments': self._serialize_attachments('account.payment', payment.id),
        }, status=201)

    @http.route(['/api/rep/payments/<int:payment_id>/attachments'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_payment_attachments(self, payment_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_payments', 'Payments')
        if perm_err:
            return perm_err
        payment = self._mobile_model('account.payment').browse(payment_id).exists()
        if not payment:
            return self._json_response(error='Payment not found', status=404)
        if payment.rep_employee_id.id not in self._scope_employee_ids(auth_emp):
            return self._json_response(error='Forbidden', status=403)
        payload = self._parse_json() or {}
        created = self._create_attachments_from_request('account.payment', payment.id, payload=payload)
        if not created:
            return self._json_response(error='No valid attachment provided', status=400)
        return self._json_response(data={
            'payment_id': payment.id,
            'attachments': self._serialize_attachments('account.payment', payment.id),
        }, status=201)

    # ------------------------------------------------------------------
    # 8. Returns: (A) Draft Credit Note & (B) Ready Inventory Return Picking
    # ------------------------------------------------------------------
    @http.route(['/api/rep/returns/credit-note'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_return_credit_note(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)

        Move = self._mobile_model('account.move')
        scope_emp_ids = self._scope_employee_ids(auth_emp)
        if request.httprequest.method == 'GET':
            domain = [('move_type', '=', 'out_refund')]
            if request.params.get('employee_id') or request.params.get('user_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain.append(('rep_employee_id', '=', target_emp.id))
            else:
                domain.append(('rep_employee_id', 'in', scope_emp_ids))
            limit, offset = self._pagination_params()
            notes = Move.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_invoice(n) for n in notes])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        partner_id = payload.get('partner_id') or payload.get('customer_id')
        lines_payload = payload.get('lines') or payload.get('products') or []
        if not partner_id or not lines_payload:
            return self._json_response(error='Missing partner_id or lines', status=400)

        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)
        company = auth_emp.company_id or request.env.company
        pricelist = self._get_partner_pricelist(partner, company)

        move_lines = []
        for item in lines_payload:
            prod_id = item.get('product_id')
            qty = float(item.get('quantity') or item.get('qty') or 0.0)
            if not prod_id or qty <= 0:
                return self._json_response(error='Each line requires product_id and quantity > 0', status=400)
            product = request.env['product.product'].sudo().browse(int(prod_id)).exists()
            if not product:
                return self._json_response(error=f'Product {prod_id} not found', status=404)
            unit_price = self._compute_pricelist_price(pricelist, product, qty)
            taxes = product.taxes_id.filtered(lambda t: t.type_tax_use == 'sale' and t.company_id == company)
            move_lines.append(Command.create({
                'product_id': product.id,
                'name': product.display_name,
                'quantity': qty,
                'price_unit': unit_price,
                'tax_ids': [Command.set(taxes.ids)],
            }))

        credit_vals = {
            'move_type': 'out_refund',
            'partner_id': partner.id,
            'company_id': company.id,
            'invoice_user_id': self._shared_app_user().id or False,
            'rep_employee_id': auth_emp.id,
            'salesperson_emp_id': auth_emp.id if auth_emp.is_salesperson_member else False,
            'invoice_date': payload.get('date') or fields.Date.context_today(auth_emp),
            'narration': payload.get('note') or False,
            'invoice_line_ids': move_lines,
        }
        if payload.get('invoice_id'):
            credit_vals['reversed_entry_id'] = int(payload['invoice_id'])

        try:
            with request.env.cr.savepoint():
                # Intentionally saved strictly as Draft for back-office accounting review.
                credit = Move.with_company(company).sudo().create(credit_vals)
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating credit note')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_invoice(credit), status=201)

    @http.route(['/api/rep/returns/picking'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_return_picking(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)

        Picking = self._mobile_model('stock.picking')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            if request.params.get('employee_id') or request.params.get('user_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                wh, err = self._require_rep_warehouse(target_emp)
                if err:
                    return err
                return_type = wh.ensure_customer_return_picking_type()
                domain = [('picking_type_id', '=', return_type.id)]
            elif auth_emp.is_app_supervisor:
                warehouses = self._scope_warehouses(auth_emp)
                return_types = warehouses.ensure_customer_return_picking_type()
                if return_types:
                    domain = ['|', ('picking_type_id', 'in', return_types.ids), ('rep_employee_id', 'in', scope_emp_ids)]
                else:
                    domain = [('picking_type_code', '=', 'incoming'), ('rep_employee_id', 'in', scope_emp_ids)]
            else:
                wh, err = self._require_rep_warehouse(auth_emp)
                if err:
                    return err
                return_type = wh.ensure_customer_return_picking_type()
                domain = [('picking_type_id', '=', return_type.id)]
            limit, offset = self._pagination_params()
            pickings = Picking.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_picking(p) for p in pickings])

        wh, err = self._require_rep_warehouse(auth_emp)
        if err:
            return err
        return_type = wh.ensure_customer_return_picking_type()

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        partner_id = payload.get('partner_id') or payload.get('customer_id')
        lines_payload = payload.get('lines') or payload.get('products') or []
        if not partner_id or not lines_payload:
            return self._json_response(error='Missing partner_id or lines', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)

        try:
            with request.env.cr.savepoint():
                picking = Picking.with_company(wh.company_id).sudo().create({
                    'picking_type_id': return_type.id,
                    'partner_id': partner.id,
                    'user_id': self._shared_app_user().id or False,
                    'rep_employee_id': auth_emp.id,
                    'location_id': return_type.default_location_src_id.id,
                    'location_dest_id': return_type.default_location_dest_id.id,
                    'origin': payload.get('origin') or f'Mobile Return ({auth_emp.name})',
                    'note': payload.get('note') or False,
                    'company_id': wh.company_id.id,
                })
                for item in lines_payload:
                    prod_id = item.get('product_id')
                    qty = float(item.get('quantity') or item.get('qty') or 0.0)
                    if not prod_id or qty <= 0:
                        return self._json_response(error='Each line requires product_id and quantity > 0', status=400)
                    product = request.env['product.product'].sudo().browse(int(prod_id)).exists()
                    if not product:
                        return self._json_response(error=f'Product {prod_id} not found', status=404)
                    move = self._mobile_model('stock.move').create({
                        'picking_id': picking.id,
                        'product_id': product.id,
                        'product_uom_qty': qty,
                        'uom_id': product.uom_id.id,
                        'location_id': return_type.default_location_src_id.id,
                        'location_dest_id': return_type.default_location_dest_id.id,
                        'company_id': wh.company_id.id,
                    })
                    if item.get('lot_id') or item.get('lot_name'):
                        ml_vals = {
                            'picking_id': picking.id,
                            'move_id': move.id,
                            'product_id': product.id,
                            'uom_id': product.uom_id.id,
                            'location_id': return_type.default_location_src_id.id,
                            'location_dest_id': return_type.default_location_dest_id.id,
                            'quantity': qty,
                            'picked': False,
                        }
                        if item.get('lot_id'):
                            ml_vals['lot_id'] = int(item['lot_id'])
                        elif item.get('lot_name'):
                            ml_vals['lot_name'] = item['lot_name']
                        self._mobile_model('stock.move.line').create(ml_vals)
                # Representative marks return as Ready (Mark as Todo); warehouse validates later.
                picking.action_confirm()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating return picking')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_picking(picking), status=201)

    # ------------------------------------------------------------------
    # 10. Route Plans & Visit Tracking (خطوط السير وسجل الزيارات)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/routes'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_routes(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_routes', 'Routes & Visits')
        if perm_err:
            return perm_err

        target_emp, err = self._resolve_target_employee(auth_emp)
        if err:
            return err

        date_str = (request.params.get('date') or '').strip()
        target_date = fields.Date.from_string(date_str) if date_str else fields.Date.context_today(auth_emp)

        RoutePlan = request.env['rep.route.plan'].sudo()
        routes = RoutePlan._matching_routes_for_employee(target_emp, target_date=target_date)

        visited_partner_ids = set(
            request.env['rep.visit.log'].sudo().search([
                ('employee_id', '=', target_emp.id),
                ('visit_date', '=', target_date),
            ]).mapped('partner_id').ids
        )

        result = []
        for route in routes:
            stops = []
            for line in route.line_ids:
                p = line.partner_id
                stops.append({
                    'line_id': line.id,
                    'sequence': line.sequence,
                    'partner_id': p.id,
                    'partner_name': p.display_name,
                    'phone': p.phone or '',
                    'street': p.street or '',
                    'city': p.city or '',
                    'latitude': float(getattr(p, 'rep_latitude', 0.0) or 0.0),
                    'longitude': float(getattr(p, 'rep_longitude', 0.0) or 0.0),
                    'visited_today': p.id in visited_partner_ids,
                    'notes': line.notes or '',
                })
            result.append({
                'id': route.id,
                'name': route.name,
                'assignment_type': route.assignment_type,
                'employee_id': route.employee_id.id if route.employee_id else None,
                'team_id': route.team_id.id if route.team_id else None,
                'team_name': route.team_id.name if route.team_id else None,
                'schedule_type': route.schedule_type,
                'day_of_week': route.day_of_week,
                'route_date': route.route_date.isoformat() if route.route_date else None,
                'stops': stops,
            })

        return self._json_response(data={
            'date': target_date.isoformat(),
            'employee_id': target_emp.id,
            'employee_name': target_emp.name,
            'routes': result,
        })

    @http.route(['/api/rep/routes/check'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_routes_check(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        partner_id = request.params.get('partner_id') or request.params.get('customer_id')
        if not partner_id:
            return self._json_response(error='Missing partner_id', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)
        target_emp, err = self._resolve_target_employee(auth_emp)
        if err:
            return err
        date_str = (request.params.get('date') or '').strip()
        target_date = fields.Date.from_string(date_str) if date_str else fields.Date.context_today(auth_emp)
        check = request.env['rep.route.plan'].sudo().check_partner_in_route(
            target_emp, partner, target_date=target_date,
        )
        return self._json_response(data={
            'partner_id': partner.id,
            'partner_name': partner.display_name,
            'date': target_date.isoformat(),
            'in_route': bool(check['in_route']),
            'has_route_today': bool(check['has_route_today']),
            'warning': check['warning'],
        })

    @http.route(['/api/rep/visits'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_visits(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_routes', 'Routes & Visits')
        if perm_err:
            return perm_err

        Visit = request.env['rep.visit.log'].sudo()
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('employee_id', 'in', scope_emp_ids)]
            if request.params.get('employee_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = [('employee_id', '=', target_emp.id)]
            if request.params.get('date'):
                domain.append(('visit_date', '=', request.params['date']))
            limit, offset = self._pagination_params()
            visits = Visit.search(domain, order='visit_datetime desc, id desc', limit=limit, offset=offset)
            return self._json_response(data=[
                {
                    'id': v.id,
                    'name': v.name,
                    'employee_id': v.employee_id.id,
                    'employee_name': v.employee_id.name,
                    'partner_id': v.partner_id.id,
                    'partner_name': v.partner_id.display_name,
                    'picking_id': v.picking_id.id if v.picking_id else None,
                    'sale_id': v.sale_id.id if v.sale_id else None,
                    'visit_datetime': v.visit_datetime.isoformat() if v.visit_datetime else None,
                    'visit_date': v.visit_date.isoformat() if v.visit_date else None,
                    'rep_latitude': v.rep_latitude,
                    'rep_longitude': v.rep_longitude,
                    'customer_latitude': v.customer_latitude,
                    'customer_longitude': v.customer_longitude,
                    'distance_meters': v.distance_meters,
                    'location_status': v.location_status,
                    'is_in_route': v.is_in_route,
                    'notes': v.notes or '',
                }
                for v in visits
            ])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        partner_id = payload.get('partner_id') or payload.get('customer_id')
        if not partner_id:
            return self._json_response(error='Missing partner_id', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)

        rep_lat = payload.get('latitude')
        rep_lng = payload.get('longitude')
        route_check = request.env['rep.route.plan'].sudo().check_partner_in_route(auth_emp, partner)
        visit = Visit.create({
            'employee_id': auth_emp.id,
            'partner_id': partner.id,
            'picking_id': int(payload['picking_id']) if payload.get('picking_id') else False,
            'sale_id': int(payload['sale_id']) if payload.get('sale_id') else False,
            'rep_latitude': float(rep_lat) if rep_lat is not None else 0.0,
            'rep_longitude': float(rep_lng) if rep_lng is not None else 0.0,
            'customer_latitude': float(getattr(partner, 'rep_latitude', 0.0) or 0.0),
            'customer_longitude': float(getattr(partner, 'rep_longitude', 0.0) or 0.0),
            'is_in_route': bool(route_check['in_route']),
            'notes': payload.get('notes') or '',
            'company_id': auth_emp.company_id.id if auth_emp.company_id else request.env.company.id,
        })
        return self._json_response(data={
            'id': visit.id,
            'location_status': visit.location_status,
            'distance_meters': visit.distance_meters,
            'is_in_route': visit.is_in_route,
            'route_warning': route_check['warning'],
        }, status=201)

    # ------------------------------------------------------------------
    # 11. Loans & Advances (السلف - hr.loan)
    # ------------------------------------------------------------------
    def _serialize_loan(self, loan):
        state_labels = dict(loan._fields['state'].selection)
        return {
            'id': loan.id,
            'name': loan.name,
            'employee_id': loan.employee_id.id,
            'employee_name': loan.employee_id.name,
            'department_name': loan.department_id.name if loan.department_id else '',
            'date': loan.date.isoformat() if loan.date else None,
            'payment_date': loan.payment_date.isoformat() if loan.payment_date else None,
            'loan_amount': float(loan.loan_amount or 0.0),
            'installment': int(loan.installment or 1),
            'total_amount': float(loan.total_amount or 0.0),
            'total_paid_amount': float(loan.total_paid_amount or 0.0),
            'balance_amount': float(loan.balance_amount or 0.0),
            'state': loan.state,
            'state_label': state_labels.get(loan.state, loan.state),
            'installment_lines': [
                {
                    'id': line.id,
                    'date': line.date.isoformat() if line.date else None,
                    'amount': float(line.amount or 0.0),
                    'paid': bool(line.paid),
                }
                for line in loan.loan_line_ids
            ],
        }

    @http.route(['/api/rep/loans'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_loans(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_loans', 'Loans & Advances')
        if perm_err:
            return perm_err
        if 'hr.loan' not in request.env:
            return self._json_response(error='Loan management module is not installed.', status=501)

        Loan = self._mobile_model('hr.loan')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('employee_id', 'in', scope_emp_ids)]
            if request.params.get('employee_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = [('employee_id', '=', target_emp.id)]
            limit, offset = self._pagination_params()
            loans = Loan.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_loan(l) for l in loans])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        try:
            loan_amount = float(payload.get('loan_amount') or 0.0)
            installment = int(payload.get('installment') or 1)
        except (TypeError, ValueError):
            return self._json_response(error='Invalid loan_amount or installment', status=400)

        if loan_amount <= 0 or installment <= 0:
            return self._json_response(error='loan_amount and installment must be > 0', status=400)

        company = auth_emp.company_id or request.env.company
        loan_vals = {
            'employee_id': auth_emp.id,
            'loan_amount': loan_amount,
            'installment': installment,
            'payment_date': payload.get('payment_date') or fields.Date.context_today(auth_emp),
            'company_id': company.id,
            'currency_id': company.currency_id.id,
        }

        try:
            with request.env.cr.savepoint():
                loan = Loan.with_company(company).sudo().create(loan_vals)
                loan.action_compute_installment()
                loan.action_submit()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating loan request')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_loan(loan), status=201)

    # ------------------------------------------------------------------
    # 12. Time Off / Leaves & Missions (اجازات ومأموريات - hr.leave)
    # ------------------------------------------------------------------
    @staticmethod
    def _leave_type_field(leave_model):
        return 'work_entry_type_id' if 'work_entry_type_id' in leave_model._fields else 'holiday_status_id'

    def _serialize_leave(self, leave):
        state_labels = dict(leave._fields['state'].selection)
        type_field = self._leave_type_field(leave)
        leave_type = getattr(leave, type_field, False)
        duration = getattr(leave, 'request_duration', None)
        is_half = bool(getattr(leave, 'request_unit_half', False) or duration in ('am', 'pm'))
        period = getattr(leave, 'request_date_from_period', None) or (duration if duration in ('am', 'pm') else None)
        return {
            'id': leave.id,
            'employee_id': leave.employee_id.id,
            'employee_name': leave.employee_id.name,
            'holiday_status_id': leave_type.id if leave_type else 0,
            'holiday_status_name': leave_type.name if leave_type else '',
            'request_date_from': leave.request_date_from.isoformat() if leave.request_date_from else None,
            'request_date_to': leave.request_date_to.isoformat() if leave.request_date_to else None,
            'number_of_days': float(leave.number_of_days or 0.0),
            'request_unit_half': is_half,
            'request_date_from_period': period,
            'description': leave.name or '',
            'state': leave.state,
            'state_label': state_labels.get(leave.state, leave.state),
            'attachments': self._serialize_attachments('hr.leave', leave.id),
        }

    @http.route(['/api/rep/leave-types'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_leave_types(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_leaves', 'Leaves & Missions')
        if perm_err:
            return perm_err
        if 'hr.leave' not in request.env:
            return self._json_response(error='Time Off module is not installed.', status=501)

        try:
            Leave = request.env['hr.leave']
            type_field = self._leave_type_field(Leave)
            leave_type_model = Leave._fields[type_field].comodel_name
            LeaveType = request.env[leave_type_model].sudo()
            domain = []
            if 'active' in LeaveType._fields:
                domain.append(('active', '=', True))
            if 'time_off_selectable' in LeaveType._fields:
                domain.append(('time_off_selectable', '=', True))
            if 'allowed_work_entry_type_ids' in Leave._fields:
                dummy = Leave.sudo().new({'employee_id': auth_emp.id})
                domain.append(('id', 'in', dummy.allowed_work_entry_type_ids.ids))
            elif 'country_id' in LeaveType._fields and auth_emp.company_id and auth_emp.company_id.country_id:
                domain = ['|', ('country_id', '=', False), ('country_id', '=', auth_emp.company_id.country_id.id)] + domain
            if auth_emp.company_id and 'company_id' in LeaveType._fields:
                domain = ['|', ('company_id', '=', False), ('company_id', '=', auth_emp.company_id.id)] + domain
            order = 'sequence asc, id asc' if 'sequence' in LeaveType._fields else 'id asc'
            types = LeaveType.search(domain, order=order)
            return self._json_response(data=[
                {
                    'id': t.id,
                    'name': t.name,
                    'requires_allocation': getattr(t, 'requires_allocation', 'no') or 'no',
                    'support_document': bool(getattr(t, 'support_document', False)),
                    'request_unit': getattr(t, 'request_unit', 'day') or 'day',
                }
                for t in types
            ])
        except Exception as exc:
            _logger.exception('Unexpected error fetching leave types')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

    @http.route(['/api/rep/leaves'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_leaves(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_leaves', 'Leaves & Missions')
        if perm_err:
            return perm_err
        if 'hr.leave' not in request.env:
            return self._json_response(error='Time Off module is not installed.', status=501)

        Leave = self._mobile_model('hr.leave')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('employee_id', 'in', scope_emp_ids)]
            if request.params.get('employee_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = [('employee_id', '=', target_emp.id)]
            limit, offset = self._pagination_params()
            leaves = Leave.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_leave(lv) for lv in leaves])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        holiday_status_id = payload.get('holiday_status_id') or payload.get('time_type_id')
        date_from = payload.get('request_date_from') or payload.get('date_from')
        date_to = payload.get('request_date_to') or payload.get('date_to') or date_from
        if not holiday_status_id or not date_from:
            return self._json_response(error='Missing holiday_status_id or request_date_from', status=400)

        type_field = self._leave_type_field(Leave)
        leave_vals = {
            'employee_id': auth_emp.id,
            type_field: int(holiday_status_id),
            'request_date_from': date_from,
            'request_date_to': date_to,
            'name': payload.get('description') or payload.get('name') or '',
        }
        if payload.get('request_unit_half'):
            period = payload.get('request_date_from_period') or 'am'
            if 'request_duration' in Leave._fields:
                leave_vals['request_duration'] = period
            elif 'request_unit_half' in Leave._fields:
                leave_vals['request_unit_half'] = True
                leave_vals['request_date_from_period'] = period

        try:
            with request.env.cr.savepoint():
                leave = Leave.sudo().create(leave_vals)
                self._create_attachments_from_request('hr.leave', leave.id, payload=payload)
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating leave request')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_leave(leave), status=201)

    @http.route(['/api/rep/leaves/<int:leave_id>/attachments'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_leave_attachments(self, leave_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_leaves', 'Leaves & Missions')
        if perm_err:
            return perm_err
        if 'hr.leave' not in request.env:
            return self._json_response(error='Time Off module is not installed.', status=501)

        leave = self._mobile_model('hr.leave').browse(leave_id).exists()
        if not leave:
            return self._json_response(error='Leave request not found', status=404)
        if leave.employee_id.id not in self._scope_employee_ids(auth_emp):
            return self._json_response(error='Forbidden', status=403)
        payload = self._parse_json() or {}
        created = self._create_attachments_from_request('hr.leave', leave.id, payload=payload)
        if not created:
            return self._json_response(error='No valid attachment provided', status=400)
        return self._json_response(data={
            'leave_id': leave.id,
            'attachments': self._serialize_attachments('hr.leave', leave.id),
        }, status=201)

    @http.route(['/api/rep/gifts/picking'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_gift_picking(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)

        Picking = self._mobile_model('stock.picking')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            if request.params.get('employee_id') or request.params.get('user_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                wh, err = self._require_rep_warehouse(target_emp)
                if err:
                    return err
                gift_type = wh.ensure_gift_picking_type()
                domain = [('picking_type_id', '=', gift_type.id)]
            elif auth_emp.is_app_supervisor:
                warehouses = self._scope_warehouses(auth_emp)
                gift_types = warehouses.ensure_gift_picking_type()
                if gift_types:
                    domain = ['|', ('picking_type_id', 'in', gift_types.ids), ('rep_employee_id', 'in', scope_emp_ids)]
                else:
                    domain = [('picking_type_code', '=', 'outgoing'), ('rep_employee_id', 'in', scope_emp_ids)]
            else:
                wh, err = self._require_rep_warehouse(auth_emp)
                if err:
                    return err
                gift_type = wh.ensure_gift_picking_type()
                domain = [('picking_type_id', '=', gift_type.id)]
            limit, offset = self._pagination_params()
            pickings = Picking.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_picking(p) for p in pickings])

        wh, err = self._require_rep_warehouse(auth_emp)
        if err:
            return err
        gift_type = wh.ensure_gift_picking_type()

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        partner_id = payload.get('partner_id') or payload.get('customer_id')
        lines_payload = payload.get('lines') or payload.get('products') or []
        if not partner_id or not lines_payload:
            return self._json_response(error='Missing partner_id or lines', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)

        try:
            with request.env.cr.savepoint():
                picking = Picking.with_company(wh.company_id).sudo().create({
                    'picking_type_id': gift_type.id,
                    'partner_id': partner.id,
                    'user_id': self._shared_app_user().id or False,
                    'rep_employee_id': auth_emp.id,
                    'location_id': gift_type.default_location_src_id.id,
                    'location_dest_id': gift_type.default_location_dest_id.id,
                    'origin': payload.get('origin') or f'صرف هدايا عملاء ({auth_emp.name})',
                    'note': payload.get('note') or False,
                    'company_id': wh.company_id.id,
                })
                for item in lines_payload:
                    prod_id = item.get('product_id')
                    qty = float(item.get('quantity') or item.get('qty') or 0.0)
                    if not prod_id or qty <= 0:
                        return self._json_response(error='Each line requires product_id and quantity > 0', status=400)
                    product = request.env['product.product'].sudo().browse(int(prod_id)).exists()
                    if not product:
                        return self._json_response(error=f'Product {prod_id} not found', status=404)
                    move = self._mobile_model('stock.move').create({
                        'picking_id': picking.id,
                        'product_id': product.id,
                        'product_uom_qty': qty,
                        'uom_id': product.uom_id.id,
                        'location_id': gift_type.default_location_src_id.id,
                        'location_dest_id': gift_type.default_location_dest_id.id,
                        'company_id': wh.company_id.id,
                    })
                    if item.get('lot_id') or item.get('lot_name'):
                        ml_vals = {
                            'picking_id': picking.id,
                            'move_id': move.id,
                            'product_id': product.id,
                            'uom_id': product.uom_id.id,
                            'location_id': gift_type.default_location_src_id.id,
                            'location_dest_id': gift_type.default_location_dest_id.id,
                            'quantity': qty,
                            'picked': False,
                        }
                        if item.get('lot_id'):
                            ml_vals['lot_id'] = int(item['lot_id'])
                        elif item.get('lot_name'):
                            ml_vals['lot_name'] = item['lot_name']
                        self._mobile_model('stock.move.line').create(ml_vals)
                picking.action_confirm()
                picking.action_assign()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating gift picking')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_picking(picking), status=201)

    # ------------------------------------------------------------------
    # 10. Route Plans & Visit Tracking (خطوط السير وسجل الزيارات)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/routes'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_routes(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_routes', 'Routes & Visits')
        if perm_err:
            return perm_err

        target_emp, err = self._resolve_target_employee(auth_emp)
        if err:
            return err

        date_str = (request.params.get('date') or '').strip()
        target_date = fields.Date.from_string(date_str) if date_str else fields.Date.context_today(auth_emp)

        RoutePlan = request.env['rep.route.plan'].sudo()
        routes = RoutePlan._matching_routes_for_employee(target_emp, target_date=target_date)

        visited_partner_ids = set(
            request.env['rep.visit.log'].sudo().search([
                ('employee_id', '=', target_emp.id),
                ('visit_date', '=', target_date),
            ]).mapped('partner_id').ids
        )

        result = []
        for route in routes:
            stops = []
            for line in route.line_ids:
                p = line.partner_id
                stops.append({
                    'line_id': line.id,
                    'sequence': line.sequence,
                    'partner_id': p.id,
                    'partner_name': p.display_name,
                    'phone': p.phone or '',
                    'street': p.street or '',
                    'city': p.city or '',
                    'latitude': float(getattr(p, 'rep_latitude', 0.0) or 0.0),
                    'longitude': float(getattr(p, 'rep_longitude', 0.0) or 0.0),
                    'visited_today': p.id in visited_partner_ids,
                    'notes': line.notes or '',
                })
            result.append({
                'id': route.id,
                'name': route.name,
                'assignment_type': route.assignment_type,
                'employee_id': route.employee_id.id if route.employee_id else None,
                'team_id': route.team_id.id if route.team_id else None,
                'team_name': route.team_id.name if route.team_id else None,
                'schedule_type': route.schedule_type,
                'day_of_week': route.day_of_week,
                'route_date': route.route_date.isoformat() if route.route_date else None,
                'stops': stops,
            })

        return self._json_response(data={
            'date': target_date.isoformat(),
            'employee_id': target_emp.id,
            'employee_name': target_emp.name,
            'routes': result,
        })

    @http.route(['/api/rep/routes/check'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_routes_check(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        partner_id = request.params.get('partner_id') or request.params.get('customer_id')
        if not partner_id:
            return self._json_response(error='Missing partner_id', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)
        target_emp, err = self._resolve_target_employee(auth_emp)
        if err:
            return err
        date_str = (request.params.get('date') or '').strip()
        target_date = fields.Date.from_string(date_str) if date_str else fields.Date.context_today(auth_emp)
        check = request.env['rep.route.plan'].sudo().check_partner_in_route(
            target_emp, partner, target_date=target_date,
        )
        return self._json_response(data={
            'partner_id': partner.id,
            'partner_name': partner.display_name,
            'date': target_date.isoformat(),
            'in_route': bool(check['in_route']),
            'has_route_today': bool(check['has_route_today']),
            'warning': check['warning'],
        })

    @http.route(['/api/rep/visits'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_visits(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_routes', 'Routes & Visits')
        if perm_err:
            return perm_err

        Visit = request.env['rep.visit.log'].sudo()
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('employee_id', 'in', scope_emp_ids)]
            if request.params.get('employee_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = [('employee_id', '=', target_emp.id)]
            if request.params.get('date'):
                domain.append(('visit_date', '=', request.params['date']))
            limit, offset = self._pagination_params()
            visits = Visit.search(domain, order='visit_datetime desc, id desc', limit=limit, offset=offset)
            return self._json_response(data=[
                {
                    'id': v.id,
                    'name': v.name,
                    'employee_id': v.employee_id.id,
                    'employee_name': v.employee_id.name,
                    'partner_id': v.partner_id.id,
                    'partner_name': v.partner_id.display_name,
                    'picking_id': v.picking_id.id if v.picking_id else None,
                    'sale_id': v.sale_id.id if v.sale_id else None,
                    'visit_datetime': v.visit_datetime.isoformat() if v.visit_datetime else None,
                    'visit_date': v.visit_date.isoformat() if v.visit_date else None,
                    'rep_latitude': v.rep_latitude,
                    'rep_longitude': v.rep_longitude,
                    'customer_latitude': v.customer_latitude,
                    'customer_longitude': v.customer_longitude,
                    'distance_meters': v.distance_meters,
                    'location_status': v.location_status,
                    'is_in_route': v.is_in_route,
                    'notes': v.notes or '',
                }
                for v in visits
            ])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        partner_id = payload.get('partner_id') or payload.get('customer_id')
        if not partner_id:
            return self._json_response(error='Missing partner_id', status=400)
        partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
        if not partner:
            return self._json_response(error='Customer not found', status=404)

        rep_lat = payload.get('latitude')
        rep_lng = payload.get('longitude')
        route_check = request.env['rep.route.plan'].sudo().check_partner_in_route(auth_emp, partner)
        visit = Visit.create({
            'employee_id': auth_emp.id,
            'partner_id': partner.id,
            'picking_id': int(payload['picking_id']) if payload.get('picking_id') else False,
            'sale_id': int(payload['sale_id']) if payload.get('sale_id') else False,
            'rep_latitude': float(rep_lat) if rep_lat is not None else 0.0,
            'rep_longitude': float(rep_lng) if rep_lng is not None else 0.0,
            'customer_latitude': float(getattr(partner, 'rep_latitude', 0.0) or 0.0),
            'customer_longitude': float(getattr(partner, 'rep_longitude', 0.0) or 0.0),
            'is_in_route': bool(route_check['in_route']),
            'notes': payload.get('notes') or '',
            'company_id': auth_emp.company_id.id if auth_emp.company_id else request.env.company.id,
        })
        return self._json_response(data={
            'id': visit.id,
            'location_status': visit.location_status,
            'distance_meters': visit.distance_meters,
            'is_in_route': visit.is_in_route,
            'route_warning': route_check['warning'],
        }, status=201)

    # ------------------------------------------------------------------
    # 11. Loans & Advances (السلف - hr.loan)
    # ------------------------------------------------------------------
    def _serialize_loan(self, loan):
        state_labels = dict(loan._fields['state'].selection)
        return {
            'id': loan.id,
            'name': loan.name,
            'employee_id': loan.employee_id.id,
            'employee_name': loan.employee_id.name,
            'department_name': loan.department_id.name if loan.department_id else '',
            'date': loan.date.isoformat() if loan.date else None,
            'payment_date': loan.payment_date.isoformat() if loan.payment_date else None,
            'loan_amount': float(loan.loan_amount or 0.0),
            'installment': int(loan.installment or 1),
            'total_amount': float(loan.total_amount or 0.0),
            'total_paid_amount': float(loan.total_paid_amount or 0.0),
            'balance_amount': float(loan.balance_amount or 0.0),
            'state': loan.state,
            'state_label': state_labels.get(loan.state, loan.state),
            'installment_lines': [
                {
                    'id': line.id,
                    'date': line.date.isoformat() if line.date else None,
                    'amount': float(line.amount or 0.0),
                    'paid': bool(line.paid),
                }
                for line in loan.loan_line_ids
            ],
        }

    @http.route(['/api/rep/loans'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_loans(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_loans', 'Loans & Advances')
        if perm_err:
            return perm_err
        if 'hr.loan' not in request.env:
            return self._json_response(error='Loan management module is not installed.', status=501)

        Loan = self._mobile_model('hr.loan')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('employee_id', 'in', scope_emp_ids)]
            if request.params.get('employee_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = [('employee_id', '=', target_emp.id)]
            limit, offset = self._pagination_params()
            loans = Loan.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_loan(l) for l in loans])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        try:
            loan_amount = float(payload.get('loan_amount') or 0.0)
            installment = int(payload.get('installment') or 1)
        except (TypeError, ValueError):
            return self._json_response(error='Invalid loan_amount or installment', status=400)

        if loan_amount <= 0 or installment <= 0:
            return self._json_response(error='loan_amount and installment must be > 0', status=400)

        company = auth_emp.company_id or request.env.company
        loan_vals = {
            'employee_id': auth_emp.id,
            'loan_amount': loan_amount,
            'installment': installment,
            'payment_date': payload.get('payment_date') or fields.Date.context_today(auth_emp),
            'company_id': company.id,
            'currency_id': company.currency_id.id,
        }

        try:
            with request.env.cr.savepoint():
                loan = Loan.with_company(company).sudo().create(loan_vals)
                loan.action_compute_installment()
                loan.action_submit()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating loan request')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_loan(loan), status=201)

    # ------------------------------------------------------------------
    # 12. Time Off / Leaves & Missions (اجازات ومأموريات - hr.leave)
    # ------------------------------------------------------------------
    @staticmethod
    def _leave_type_field(leave_model):
        return 'work_entry_type_id' if 'work_entry_type_id' in leave_model._fields else 'holiday_status_id'

    def _serialize_leave(self, leave):
        state_labels = dict(leave._fields['state'].selection)
        type_field = self._leave_type_field(leave)
        leave_type = getattr(leave, type_field, False)
        duration = getattr(leave, 'request_duration', None)
        is_half = bool(getattr(leave, 'request_unit_half', False) or duration in ('am', 'pm'))
        period = getattr(leave, 'request_date_from_period', None) or (duration if duration in ('am', 'pm') else None)
        return {
            'id': leave.id,
            'employee_id': leave.employee_id.id,
            'employee_name': leave.employee_id.name,
            'holiday_status_id': leave_type.id if leave_type else 0,
            'holiday_status_name': leave_type.name if leave_type else '',
            'request_date_from': leave.request_date_from.isoformat() if leave.request_date_from else None,
            'request_date_to': leave.request_date_to.isoformat() if leave.request_date_to else None,
            'number_of_days': float(leave.number_of_days or 0.0),
            'request_unit_half': is_half,
            'request_date_from_period': period,
            'description': leave.name or '',
            'state': leave.state,
            'state_label': state_labels.get(leave.state, leave.state),
            'attachments': self._serialize_attachments('hr.leave', leave.id),
        }

    @http.route(['/api/rep/leave-types'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_leave_types(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_leaves', 'Leaves & Missions')
        if perm_err:
            return perm_err
        if 'hr.leave' not in request.env:
            return self._json_response(error='Time Off module is not installed.', status=501)

        try:
            Leave = request.env['hr.leave']
            type_field = self._leave_type_field(Leave)
            leave_type_model = Leave._fields[type_field].comodel_name
            LeaveType = request.env[leave_type_model].sudo()
            domain = []
            if 'active' in LeaveType._fields:
                domain.append(('active', '=', True))
            if 'time_off_selectable' in LeaveType._fields:
                domain.append(('time_off_selectable', '=', True))
            if 'allowed_work_entry_type_ids' in Leave._fields:
                dummy = Leave.sudo().new({'employee_id': auth_emp.id})
                domain.append(('id', 'in', dummy.allowed_work_entry_type_ids.ids))
            elif 'country_id' in LeaveType._fields and auth_emp.company_id and auth_emp.company_id.country_id:
                domain = ['|', ('country_id', '=', False), ('country_id', '=', auth_emp.company_id.country_id.id)] + domain
            if auth_emp.company_id and 'company_id' in LeaveType._fields:
                domain = ['|', ('company_id', '=', False), ('company_id', '=', auth_emp.company_id.id)] + domain
            order = 'sequence asc, id asc' if 'sequence' in LeaveType._fields else 'id asc'
            types = LeaveType.search(domain, order=order)
            return self._json_response(data=[
                {
                    'id': t.id,
                    'name': t.name,
                    'requires_allocation': getattr(t, 'requires_allocation', 'no') or 'no',
                    'support_document': bool(getattr(t, 'support_document', False)),
                    'request_unit': getattr(t, 'request_unit', 'day') or 'day',
                }
                for t in types
            ])
        except Exception as exc:
            _logger.exception('Unexpected error fetching leave types')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

    @http.route(['/api/rep/leaves'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_leaves(self, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_leaves', 'Leaves & Missions')
        if perm_err:
            return perm_err
        if 'hr.leave' not in request.env:
            return self._json_response(error='Time Off module is not installed.', status=501)

        Leave = self._mobile_model('hr.leave')
        scope_emp_ids = self._scope_employee_ids(auth_emp)

        if request.httprequest.method == 'GET':
            domain = [('employee_id', 'in', scope_emp_ids)]
            if request.params.get('employee_id'):
                target_emp, err = self._resolve_target_employee(auth_emp)
                if err:
                    return err
                domain = [('employee_id', '=', target_emp.id)]
            limit, offset = self._pagination_params()
            leaves = Leave.search(domain, order='id desc', limit=limit, offset=offset)
            return self._json_response(data=[self._serialize_leave(lv) for lv in leaves])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        holiday_status_id = payload.get('holiday_status_id') or payload.get('time_type_id')
        date_from = payload.get('request_date_from') or payload.get('date_from')
        date_to = payload.get('request_date_to') or payload.get('date_to') or date_from
        if not holiday_status_id or not date_from:
            return self._json_response(error='Missing holiday_status_id or request_date_from', status=400)

        type_field = self._leave_type_field(Leave)
        leave_vals = {
            'employee_id': auth_emp.id,
            type_field: int(holiday_status_id),
            'request_date_from': date_from,
            'request_date_to': date_to,
            'name': payload.get('description') or payload.get('name') or '',
        }
        if payload.get('request_unit_half'):
            period = payload.get('request_date_from_period') or 'am'
            if 'request_duration' in Leave._fields:
                leave_vals['request_duration'] = period
            elif 'request_unit_half' in Leave._fields:
                leave_vals['request_unit_half'] = True
                leave_vals['request_date_from_period'] = period

        try:
            with request.env.cr.savepoint():
                leave = Leave.sudo().create(leave_vals)
                self._create_attachments_from_request('hr.leave', leave.id, payload=payload)
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        except Exception as exc:
            _logger.exception('Unexpected error creating leave request')
            return self._json_response(error=f'{type(exc).__name__}: {exc}', status=500)

        return self._json_response(data=self._serialize_leave(leave), status=201)

    @http.route(['/api/rep/leaves/<int:leave_id>/attachments'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_leave_attachments(self, leave_id, **kwargs):
        auth_emp = self._authenticate()
        if not auth_emp:
            return self._json_response(error='Unauthorized', status=401)
        perm_err = self._require_permission(auth_emp, 'app_show_leaves', 'Leaves & Missions')
        if perm_err:
            return perm_err
        if 'hr.leave' not in request.env:
            return self._json_response(error='Time Off module is not installed.', status=501)

        leave = self._mobile_model('hr.leave').browse(leave_id).exists()
        if not leave:
            return self._json_response(error='Leave request not found', status=404)
        if leave.employee_id.id not in self._scope_employee_ids(auth_emp):
            return self._json_response(error='Forbidden', status=403)
        payload = self._parse_json() or {}
        created = self._create_attachments_from_request('hr.leave', leave.id, payload=payload)
        if not created:
            return self._json_response(error='No valid attachment provided', status=400)
        return self._json_response(data={
            'leave_id': leave.id,
            'attachments': self._serialize_attachments('hr.leave', leave.id),
        }, status=201)
