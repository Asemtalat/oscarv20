# -*- coding: utf-8 -*-
import json
import logging
from odoo import Command, fields, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

_logger = logging.getLogger(__name__)

CHEQUE_KEYWORD = 'شيك'


class RepresentativesAPIController(http.Controller):
    """REST API for the Representatives Mobile App aligned with Oscar V20 workflows."""

    # ------------------------------------------------------------------
    # Core HTTP / Auth / Scope Helpers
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
        today = fields.Date.context_today(request.env.user)
        user = request.env['res.users'].sudo().search([
            ('daily_api_token', '=', token),
            ('daily_token_date', '=', today),
            ('active', '=', True),
        ], limit=1)
        if not user or not user.has_api_access():
            return False
        request.update_env(user=user)
        return user

    @staticmethod
    def _role_key(user):
        if user.is_api_admin():
            return 'admin'
        if user.is_api_supervisor():
            return 'supervisor'
        if user.is_api_delegate():
            return 'representative'
        return 'user'

    def _scope_user_ids(self, auth_user):
        if auth_user.is_api_admin():
            return request.env['res.users'].sudo().search([('share', '=', False), ('active', '=', True)]).ids
        if auth_user.is_api_supervisor():
            return (auth_user | auth_user.sudo().subordinate_ids).ids
        return [auth_user.id]

    def _resolve_target_user(self, auth_user, explicit_user_id=None):
        if not explicit_user_id:
            return auth_user, None
        try:
            target = request.env['res.users'].sudo().browse(int(explicit_user_id)).exists()
        except (TypeError, ValueError):
            return None, self._json_response(error='Invalid user_id', status=400)
        if not target:
            return None, self._json_response(error='User not found', status=404)
        if target.id not in self._scope_user_ids(auth_user):
            return None, self._json_response(error='Forbidden', status=403)
        return target, None

    def _require_rep_warehouse(self, user):
        wh = user.sudo().get_rep_warehouse()
        if not wh:
            return None, self._json_response(
                error='No warehouse assigned to this representative.',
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
    def _serialize_user_profile(self, user):
        wh = user.sudo().get_rep_warehouse()
        journal = user.sudo().rep_journal_id
        emp = request.env['hr.employee'].sudo().search([('user_id', '=', user.id)], limit=1)
        return {
            'id': user.id,
            'name': user.name,
            'login': user.login,
            'email': user.email or '',
            'mobile': user.partner_id.phone or '',
            'role': self._role_key(user),
            'roles': user.api_role_labels(),
            'employee_id': emp.id if emp else None,
            'app_role': emp.app_role if emp else None,
            'supervisor_id': user.supervisor_id.id if user.supervisor_id else None,
            'warehouse': {
                'id': wh.id,
                'name': wh.name,
                'code': wh.code,
                'lot_stock_id': wh.lot_stock_id.id,
                'return_picking_type_id': wh.return_picking_type_id.id if wh.return_picking_type_id else None,
            } if wh else None,
            'journal': self._serialize_journal(journal) if journal else None,
        }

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
            'type': journal.type,
            'payment_method_lines': methods,
        }

    def _serialize_customer(self, partner):
        pricelist = partner.property_product_pricelist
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
            'salesperson_user_id': partner.user_id.id if partner.user_id else None,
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
                'tracking': move.product_id.tracking,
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
            'warehouse_id': order.warehouse_id.id if order.warehouse_id else None,
            'salesperson_user_id': order.user_id.id if order.user_id else None,
            'salesperson_employee_id': order.sales_person.id if getattr(order, 'sales_person', False) else None,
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

    # ------------------------------------------------------------------
    # 1. Authentication & Profile
    # ------------------------------------------------------------------
    @http.route(['/api/rep/login'], type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_login(self, **kwargs):
        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)
        identifier = (payload.get('login') or payload.get('email_or_mobile') or '').strip()
        password = payload.get('password') or ''
        if not identifier or not password:
            return self._json_response(error='Missing login or password', status=400)

        user = request.env['res.users'].sudo().search([
            '|', '|',
            ('login', '=', identifier),
            ('email', '=', identifier),
            ('partner_id.phone', '=', identifier),
        ], limit=1)
        login_name = user.login if user else identifier
        try:
            auth_info = request.env['res.users'].sudo().authenticate(
                {'type': 'password', 'login': login_name, 'password': password},
                {'interactive': False},
            )
            uid = auth_info.get('uid')
        except Exception as exc:
            _logger.warning('Rep login failed for %s: %s', login_name, exc)
            return self._json_response(error='Invalid credentials', status=401)
        if not uid:
            return self._json_response(error='Invalid credentials', status=401)

        user = request.env['res.users'].sudo().browse(uid).exists()
        if not user or not user.active or not user.has_api_access():
            return self._json_response(error='User does not have mobile app access', status=403)

        token = user.generate_daily_api_token()
        profile = self._serialize_user_profile(user)
        return self._json_response(data={'token': token, 'profile': profile})

    @http.route(['/api/rep/me'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_me(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        profile = self._serialize_user_profile(auth_user)
        if auth_user.is_api_supervisor() or auth_user.is_api_admin():
            subs = request.env['res.users'].sudo().search([('id', 'in', self._scope_user_ids(auth_user)), ('id', '!=', auth_user.id)])
            profile['subordinates'] = [self._serialize_user_profile(u) for u in subs]
        return self._json_response(data=profile)

    # ------------------------------------------------------------------
    # 2. Products & Representative Warehouse Stock / Lots
    # ------------------------------------------------------------------
    @http.route(['/api/rep/products'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_products(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)

        target_user, err = self._resolve_target_user(auth_user, request.params.get('user_id'))
        if err:
            return err
        wh, err = self._require_rep_warehouse(target_user)
        if err:
            return err

        partner = None
        partner_id = request.params.get('partner_id')
        if partner_id:
            try:
                partner = request.env['res.partner'].sudo().browse(int(partner_id)).exists()
            except (TypeError, ValueError):
                return self._json_response(error='Invalid partner_id', status=400)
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
                'tracking': prod.tracking,
                'unit_price': self._compute_pricelist_price(pricelist, prod, 1.0),
                'pricelist_id': pricelist.id if pricelist else None,
                'taxes': [{'id': t.id, 'name': t.name, 'amount': t.amount} for t in taxes],
                'warehouse_id': wh.id,
                **stock_info,
            })
        return self._json_response(data=data)

    @http.route(['/api/rep/pricelists'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_pricelists(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        company = auth_user.company_id or request.env.company
        pricelists = request.env['product.pricelist'].sudo().search([
            ('active', '=', True),
            ('company_id', 'in', [company.id, False]),
        ], order='sequence asc, id asc')
        return self._json_response(data=[
            {
                'id': p.id,
                'name': p.name,
                'currency': p.currency_id.name if p.currency_id else 'EGP',
            }
            for p in pricelists
        ])

    # ------------------------------------------------------------------
    # 3. Customers (2-Way Sync with Tag + Pricelist)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/customers', '/api/rep/customers/<int:partner_id>'],
                type='http', auth='public', methods=['GET', 'POST', 'PUT'], csrf=False, cors='*')
    def rep_customers(self, partner_id=None, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)

        Partner = request.env['res.partner'].sudo()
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
                'user_id': auth_user.id,
                'category_id': [Command.link(customer_tag.id)],
            }
            if payload.get('pricelist_id'):
                vals['property_product_pricelist'] = int(payload['pricelist_id'])
            partner = Partner.create(vals)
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
        if vals:
            partner.write(vals)
        return self._json_response(data=self._serialize_customer(partner))

    # ------------------------------------------------------------------
    # 4. Sale Orders (Pricelist-Enforced, Direct Confirm, No Edit on Price/Tax)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/orders', '/api/rep/orders/<int:order_id>'],
                type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_orders(self, order_id=None, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)

        SaleOrder = request.env['sale.order'].sudo()
        scope_ids = self._scope_user_ids(auth_user)

        if request.httprequest.method == 'GET':
            if order_id:
                order = SaleOrder.browse(order_id).exists()
                if not order:
                    return self._json_response(error='Sale order not found', status=404)
                if not auth_user.is_api_admin() and order.user_id.id not in scope_ids:
                    return self._json_response(error='Forbidden', status=403)
                return self._json_response(data=self._serialize_order(order))

            explicit_uid = request.params.get('user_id')
            if explicit_uid:
                target_user, err = self._resolve_target_user(auth_user, explicit_uid)
                if err:
                    return err
                domain = [('user_id', '=', target_user.id)]
            else:
                domain = [] if auth_user.is_api_admin() else [('user_id', 'in', scope_ids)]
            orders = SaleOrder.search(domain, order='date_order desc, id desc')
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
        wh, err = self._require_rep_warehouse(auth_user)
        if err:
            return err

        emp = request.env['hr.employee'].sudo().search([('user_id', '=', auth_user.id)], limit=1)
        pricelist = self._get_partner_pricelist(partner, wh.company_id)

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
                'product_uom_id': product.uom_id.id,
            }))

        order_vals = {
            'partner_id': partner.id,
            'pricelist_id': pricelist.id if pricelist else False,
            'warehouse_id': wh.id,
            'company_id': wh.company_id.id,
            'user_id': auth_user.id,
            'order_line': order_lines,
        }
        if emp:
            order_vals['sales_person'] = emp.id
        if auth_user.partner_id:
            order_vals['sales_person_id'] = auth_user.partner_id.id

        try:
            with request.env.cr.savepoint():
                order = SaleOrder.with_user(auth_user).sudo().create(order_vals)
                if payload.get('confirm', True):
                    order.action_confirm()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)

        return self._json_response(data=self._serialize_order(order), status=201)

    @http.route(['/api/rep/orders/<int:order_id>/confirm'], type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_order_confirm(self, order_id, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        order = request.env['sale.order'].sudo().browse(order_id).exists()
        if not order:
            return self._json_response(error='Sale order not found', status=404)
        if not auth_user.is_api_admin() and order.user_id.id not in self._scope_user_ids(auth_user):
            return self._json_response(error='Forbidden', status=403)
        try:
            with request.env.cr.savepoint():
                order.action_confirm()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)
        return self._json_response(data=self._serialize_order(order))

    # ------------------------------------------------------------------
    # 5. Deliveries, Lots/Expiry & Backorder Handling
    # ------------------------------------------------------------------
    @http.route(['/api/rep/deliveries', '/api/rep/deliveries/<int:picking_id>'],
                type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_deliveries(self, picking_id=None, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        explicit_uid = request.params.get('user_id')
        target_user, err = self._resolve_target_user(auth_user, explicit_uid)
        if err:
            return err
        wh, err = self._require_rep_warehouse(target_user)
        if err:
            return err

        Picking = request.env['stock.picking'].sudo()
        scope_wh_ids = request.env['res.users'].sudo().browse(self._scope_user_ids(auth_user)).mapped(
            lambda u: u.get_rep_warehouse().id
        )
        if picking_id:
            picking = Picking.browse(picking_id).exists()
            if not picking or picking.picking_type_code != 'outgoing':
                return self._json_response(error='Delivery not found', status=404)
            if not auth_user.is_api_admin() and picking.picking_type_id.warehouse_id.id not in scope_wh_ids:
                return self._json_response(error='Forbidden', status=403)
            return self._json_response(data=self._serialize_picking(picking))

        domain = [('picking_type_code', '=', 'outgoing')]
        if explicit_uid or not auth_user.is_api_admin():
            domain.append(('picking_type_id.warehouse_id', '=', wh.id))
        if request.params.get('sale_id'):
            domain.append(('sale_id', '=', int(request.params['sale_id'])))
        if request.params.get('state'):
            domain.append(('state', '=', request.params['state']))
        pickings = Picking.search(domain, order='id desc')
        return self._json_response(data=[self._serialize_picking(p) for p in pickings])

    @http.route(['/api/rep/deliveries/<int:picking_id>/validate'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_delivery_validate(self, picking_id, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        wh, err = self._require_rep_warehouse(auth_user)
        if err:
            return err

        picking = request.env['stock.picking'].sudo().browse(picking_id).exists()
        if not picking or picking.picking_type_code != 'outgoing':
            return self._json_response(error='Delivery not found', status=404)
        if not auth_user.is_api_admin() and picking.picking_type_id.warehouse_id.id != wh.id:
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
                if move.product_id.tracking != 'none' and qty > 0 and not lot_id:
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
                    request.env['stock.move.line'].sudo().create(ml_vals)
        else:
            for move in picking.move_ids:
                if move.move_line_ids:
                    move.move_line_ids.write({'picked': True})

        try:
            ctx = {'skip_sms': True}
            if backorder_action == 'create':
                ctx['skip_backorder'] = True
            elif backorder_action == 'cancel':
                ctx['skip_backorder'] = True
                ctx['picking_ids_not_to_backorder'] = picking.ids
            res = picking.with_context(**ctx).button_validate()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)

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
        return self._json_response(data={
            'requires_backorder': False,
            'delivery': self._serialize_picking(picking),
            'backorder_ids': backorders.ids,
            'sale_delivery_status': picking.sale_id.delivery_status if picking.sale_id else None,
        })

    # ------------------------------------------------------------------
    # 6. Invoices (Linked via sale.order._create_invoices)
    # ------------------------------------------------------------------
    @http.route(['/api/rep/orders/<int:order_id>/create_invoice'],
                type='http', auth='public', methods=['POST'], csrf=False, cors='*')
    def rep_order_create_invoice(self, order_id, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        order = request.env['sale.order'].sudo().browse(order_id).exists()
        if not order:
            return self._json_response(error='Sale order not found', status=404)
        if not auth_user.is_api_admin() and order.user_id.id not in self._scope_user_ids(auth_user):
            return self._json_response(error='Forbidden', status=403)

        payload = self._parse_json() or {}
        try:
            with request.env.cr.savepoint():
                invoices = order._create_invoices()
                if payload.get('post'):
                    invoices.action_post()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)

        return self._json_response(data={
            'invoices': [self._serialize_invoice(inv) for inv in invoices],
            'invoice_status': order.invoice_status,
            'delivery_status': order.delivery_status,
        }, status=201)

    @http.route(['/api/rep/invoices', '/api/rep/invoices/<int:invoice_id>'],
                type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_invoices(self, invoice_id=None, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)

        Move = request.env['account.move'].sudo()
        scope_ids = self._scope_user_ids(auth_user)
        if invoice_id:
            inv = Move.browse(invoice_id).exists()
            if not inv or inv.move_type != 'out_invoice':
                return self._json_response(error='Invoice not found', status=404)
            if not auth_user.is_api_admin() and inv.invoice_user_id.id not in scope_ids:
                return self._json_response(error='Forbidden', status=403)
            return self._json_response(data=self._serialize_invoice(inv))

        domain = [('move_type', '=', 'out_invoice')]
        explicit_uid = request.params.get('user_id')
        if explicit_uid:
            target_user, err = self._resolve_target_user(auth_user, explicit_uid)
            if err:
                return err
            domain.append(('invoice_user_id', '=', target_user.id))
        elif not auth_user.is_api_admin():
            domain.append(('invoice_user_id', 'in', scope_ids))
        invoices = Move.search(domain, order='invoice_date desc, id desc')
        return self._json_response(data=[self._serialize_invoice(inv) for inv in invoices])

    # ------------------------------------------------------------------
    # 7. Customer Payments & Cheques
    # ------------------------------------------------------------------
    @http.route(['/api/rep/payment-config'], type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    def rep_payment_config(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        journal = auth_user.sudo().rep_journal_id
        if not journal:
            return self._json_response(error='No payment journal assigned to this representative.', status=400)
        return self._json_response(data=self._serialize_journal(journal))

    @http.route(['/api/rep/payments'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_payments(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)

        Payment = request.env['account.payment'].sudo()
        scope_ids = self._scope_user_ids(auth_user)

        if request.httprequest.method == 'GET':
            domain = [('partner_type', '=', 'customer')]
            explicit_uid = request.params.get('user_id')
            if explicit_uid:
                target_user, err = self._resolve_target_user(auth_user, explicit_uid)
                if err:
                    return err
                domain.append(('create_uid', '=', target_user.id))
            elif not auth_user.is_api_admin():
                domain.append(('create_uid', 'in', scope_ids))
            payments = Payment.search(domain, order='date desc, id desc')
            return self._json_response(data=[
                {
                    'id': p.id,
                    'name': p.name,
                    'state': p.state,
                    'partner_id': p.partner_id.id,
                    'partner_name': p.partner_id.display_name,
                    'amount': p.amount,
                    'date': p.date.isoformat() if p.date else None,
                    'memo': p.memo or '',
                    'journal_id': p.journal_id.id,
                    'journal_name': p.journal_id.name,
                    'payment_method_line_id': p.payment_method_line_id.id if p.payment_method_line_id else None,
                    'payment_method_name': p.payment_method_line_id.name if p.payment_method_line_id else '',
                    'is_cheque': bool(getattr(p, 'is_cheque', False)),
                    'check_info': bool(getattr(p, 'check_info', False)),
                    'due_date': p.due_date.isoformat() if getattr(p, 'due_date', False) else None,
                    'check_number_info': getattr(p, 'check_number_info', '') or '',
                    'bank_name': getattr(p, 'bank_name', '') or '',
                }
                for p in payments
            ])

        payload = self._parse_json()
        if not payload:
            return self._json_response(error='Invalid JSON payload', status=400)

        journal = auth_user.sudo().rep_journal_id
        if not journal:
            return self._json_response(error='No payment journal assigned to this representative.', status=400)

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
            'date': payload.get('date') or fields.Date.context_today(auth_user),
            'memo': payload.get('memo') or '',
            'is_cheque': is_cheque,
            'check_info': is_cheque,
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
                payment = Payment.with_user(auth_user).sudo().create(payment_vals)
                payment.action_post()
                if payload.get('invoice_id'):
                    inv = request.env['account.move'].sudo().browse(int(payload['invoice_id'])).exists()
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

        return self._json_response(data={
            'id': payment.id,
            'name': payment.name,
            'state': payment.state,
            'journal_id': payment.journal_id.id,
            'journal_name': payment.journal_id.name,
            'amount': payment.amount,
            'is_cheque': payment.is_cheque,
        }, status=201)

    # ------------------------------------------------------------------
    # 8. Returns: (A) Draft Credit Note & (B) Ready Inventory Return Picking
    # ------------------------------------------------------------------
    @http.route(['/api/rep/returns/credit-note'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_return_credit_note(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)

        Move = request.env['account.move'].sudo()
        scope_ids = self._scope_user_ids(auth_user)
        if request.httprequest.method == 'GET':
            domain = [('move_type', '=', 'out_refund')]
            if not auth_user.is_api_admin():
                domain.append(('invoice_user_id', 'in', scope_ids))
            notes = Move.search(domain, order='id desc')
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
        company = auth_user.company_id or request.env.company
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
            'invoice_user_id': auth_user.id,
            'invoice_date': payload.get('date') or fields.Date.context_today(auth_user),
            'narration': payload.get('note') or False,
            'invoice_line_ids': move_lines,
        }
        if payload.get('invoice_id'):
            credit_vals['reversed_entry_id'] = int(payload['invoice_id'])

        try:
            with request.env.cr.savepoint():
                # Intentionally saved strictly as Draft for back-office accounting review.
                credit = Move.create(credit_vals)
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)

        return self._json_response(data=self._serialize_invoice(credit), status=201)

    @http.route(['/api/rep/returns/picking'], type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def rep_return_picking(self, **kwargs):
        auth_user = self._authenticate()
        if not auth_user:
            return self._json_response(error='Unauthorized', status=401)
        explicit_uid = request.params.get('user_id') if request.httprequest.method == 'GET' else None
        target_user, err = self._resolve_target_user(auth_user, explicit_uid)
        if err:
            return err
        wh, err = self._require_rep_warehouse(target_user)
        if err:
            return err

        return_type = wh.ensure_customer_return_picking_type()
        Picking = request.env['stock.picking'].sudo()

        if request.httprequest.method == 'GET':
            domain = [('picking_type_id', '=', return_type.id)]
            pickings = Picking.search(domain, order='id desc')
            return self._json_response(data=[self._serialize_picking(p) for p in pickings])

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
                picking = Picking.create({
                    'picking_type_id': return_type.id,
                    'partner_id': partner.id,
                    'location_id': return_type.default_location_src_id.id,
                    'location_dest_id': return_type.default_location_dest_id.id,
                    'origin': payload.get('origin') or f'Mobile Return ({auth_user.name})',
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
                    move = request.env['stock.move'].sudo().create({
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
                        request.env['stock.move.line'].sudo().create(ml_vals)
                # Representative marks return as Ready (Mark as Todo); warehouse validates later.
                picking.action_confirm()
        except (ValidationError, UserError) as exc:
            return self._json_response(error=str(exc), status=422)

        return self._json_response(data=self._serialize_picking(picking), status=201)
