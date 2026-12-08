# -*- coding: utf-8 -*-
"""Idempotent seed script for all Oscar V20 Representatives 13-minute voice workflows.

Creates employee-only Supervisor & Representative profiles (`hr.employee`) WITHOUT
creating or consuming paid Odoo `res.users` licenses, and stamps the readonly
`rep_employee_id` field across customers, sale orders, deliveries, invoices,
credit notes, payments, and return pickings.

Run inside Odoo 20 shell (targeting TEST-30-11 or oscarv20):
    odoo shell -d oscarv20 --no-http < addons/oscarv20/representatives_api/tools/seed_13min_voice_data.py
"""
from datetime import datetime, timedelta
from odoo import Command, fields


def run_seed(env):
    company = env.company
    today = fields.Date.context_today(env.user)
    now = datetime.utcnow()

    # ------------------------------------------------------------------
    # 0. Clean up legacy mojibake tags/partners & detach any legacy demo res.users
    # ------------------------------------------------------------------
    Tag = env['res.partner.category'].sudo()
    customer_tag = Tag.search([('name', '=', 'عميل')], limit=1)
    if not customer_tag:
        customer_tag = Tag.create({'name': 'عميل'})

    bad_tags = Tag.search([('name', 'like', 'Ø%')])
    if bad_tags:
        linked_partners = env['res.partner'].sudo().search([('category_id', 'in', bad_tags.ids)])
        for p in linked_partners:
            p.write({'category_id': [Command.link(customer_tag.id)] + [Command.unlink(bt.id) for bt in bad_tags]})
        bad_tags.unlink()

    bad_partners = env['res.partner'].sudo().search([('name', 'like', 'Ù%')])
    for bp in bad_partners:
        bp.write({'active': False})

    legacy_demo_logins = [
        'fady.sup@oscar.local',
        'mohamed.rep@oscar.local',
        'ahmed.rep@oscar.local',
        'staff.noapp@oscar.local',
    ]
    Users = env['res.users'].sudo()
    Employee = env['hr.employee'].sudo()

    # Detach and archive any previously auto-provisioned demo users so zero Odoo licenses are used
    legacy_users = Users.with_context(active_test=False).search([('login', 'in', legacy_demo_logins), ('id', '>', 2)])
    if legacy_users:
        for emp in Employee.with_context(active_test=False).search([('user_id', 'in', legacy_users.ids)]):
            emp.write({'user_id': False})
        active_legacy = legacy_users.filtered(lambda u: u.active)
        if active_legacy:
            active_legacy.write({'active': False})

    # ------------------------------------------------------------------
    # 1. Sale Tax (14%) & Payment Journals
    # ------------------------------------------------------------------
    Tax = env['account.tax'].sudo()
    vat_tax = Tax.search([
        ('type_tax_use', '=', 'sale'),
        ('company_id', '=', company.id),
        ('amount', '=', 14.0),
    ], limit=1)
    if not vat_tax:
        vat_tax = Tax.search([
            ('type_tax_use', '=', 'sale'),
            ('company_id', '=', company.id),
            ('active', '=', True),
        ], limit=1)

    Journal = env['account.journal'].sudo()
    PaymentMethod = env['account.payment.method'].sudo()
    manual_in = PaymentMethod.search([('payment_type', '=', 'inbound'), ('code', '=', 'manual')], limit=1)

    def ensure_rep_journal(name, code):
        j = Journal.search([('name', '=', name), ('company_id', '=', company.id)], limit=1)
        if not j:
            j = Journal.search([('code', '=', code), ('company_id', '=', company.id)], limit=1)
        if not j:
            j = Journal.create({
                'name': name,
                'type': 'cash',
                'code': code,
                'company_id': company.id,
            })
        if manual_in:
            if not j.inbound_payment_method_line_ids.filtered(lambda l: 'شيك' not in (l.name or '') and 'check' not in (l.name or '').lower()):
                j.write({
                    'inbound_payment_method_line_ids': [
                        Command.create({'name': 'تحصيل نقدي', 'payment_method_id': manual_in.id}),
                    ]
                })
            if not j.inbound_payment_method_line_ids.filtered(lambda l: 'شيك' in (l.name or '')):
                j.write({
                    'inbound_payment_method_line_ids': [
                        Command.create({'name': 'شيك', 'payment_method_id': manual_in.id}),
                    ]
                })
        return j

    j_fady = ensure_rep_journal('خزينة المشرف فادي', 'RPF1')
    j_moh = ensure_rep_journal('خزينة المندوب محمد', 'RPM1')
    j_ahm = ensure_rep_journal('خزينة المندوب أحمد', 'RPA1')

    # ------------------------------------------------------------------
    # 2. Rep Warehouses + Customer Returns Picking Type
    # ------------------------------------------------------------------
    Warehouse = env['stock.warehouse'].sudo()

    def ensure_warehouse(name, code):
        wh = Warehouse.search([('code', '=', code), ('company_id', '=', company.id)], limit=1)
        if not wh:
            wh = Warehouse.create({'name': name, 'code': code, 'company_id': company.id})
        wh.ensure_customer_return_picking_type()
        return wh

    wh_fady = ensure_warehouse('مخزن المشرف فادي', 'REPF')
    wh_moh = ensure_warehouse('مخزن المندوب محمد', 'REPM')
    wh_ahm = ensure_warehouse('مخزن المندوب أحمد', 'REPA')

    # ------------------------------------------------------------------
    # 3. Employee-Only Profiles (Checkboxes + Mobile App Tab, NO res.users)
    # ------------------------------------------------------------------
    def ensure_app_employee(name, work_email, is_sup, is_rep, mobile, journal=None, warehouse=None, supervisor_emp=None):
        emp = Employee.search([
            '|', ('app_login', '=', work_email), ('work_email', '=', work_email),
            ('company_id', '=', company.id),
        ], limit=1)
        vals = {
            'name': name,
            'work_email': work_email,
            'mobile_phone': mobile,
            'company_id': company.id,
            'user_id': False,  # Explicitly no Odoo user license consumed
            'is_app_supervisor': bool(is_sup),
            'is_app_rep': bool(is_rep),
            'app_login': work_email,
            'app_password': 'rep123',
            'app_journal_id': journal.id if journal else False,
            'app_supervisor_id': supervisor_emp.id if supervisor_emp else False,
        }
        if emp:
            emp.write(vals)
        else:
            emp = Employee.create(vals)
        if warehouse and (is_sup or is_rep):
            warehouse.sudo().write({'rep_employee_id': emp.id})
        return emp

    emp_fady = ensure_app_employee(
        'فادي - مشرف مبيعات', 'fady.sup@oscar.local', True, False, '01000000001',
        journal=j_fady, warehouse=wh_fady,
    )
    emp_moh = ensure_app_employee(
        'محمد - مندوب مبيعات', 'mohamed.rep@oscar.local', False, True, '01000000002',
        journal=j_moh, warehouse=wh_moh, supervisor_emp=emp_fady,
    )
    emp_ahm = ensure_app_employee(
        'أحمد - مندوب مبيعات', 'ahmed.rep@oscar.local', False, True, '01000000003',
        journal=j_ahm, warehouse=wh_ahm, supervisor_emp=emp_fady,
    )
    ensure_app_employee(
        'موظف داخلي بدون تطبيق', 'staff.noapp@oscar.local', False, False, '01000000009',
    )

    # ------------------------------------------------------------------
    # 4. Products (Storable Lot-Tracked, Untracked, Out-of-Stock, Non-Sellable)
    # ------------------------------------------------------------------
    Product = env['product.product'].sudo()
    Lot = env['stock.lot'].sudo()
    Quant = env['stock.quant'].sudo()
    Pricelist = env['product.pricelist'].sudo()

    def ensure_product(code, name, list_price, tracking='lot', sale_ok=True):
        resolved_tracking = tracking if tracking in ('lot', 'serial') else False
        prod = Product.search([('default_code', '=', code)], limit=1)
        vals = {
            'name': name,
            'default_code': code,
            'barcode': f'622000{code[-3:].zfill(3)}',
            'list_price': list_price,
            'type': 'consu',
            'is_storable': True,
            'sale_ok': sale_ok,
            'active': True,
        }
        if 'taxes_id' in Product._fields and vat_tax:
            vals['taxes_id'] = [Command.set([vat_tax.id])]
        if 'invoice_policy' in Product._fields:
            vals['invoice_policy'] = 'order'
        if prod:
            if not prod.tracking and resolved_tracking and not Quant.search_count([('product_id', '=', prod.id), ('quantity', '>', 0), ('lot_id', '=', False)]):
                vals['tracking'] = resolved_tracking
            elif resolved_tracking is False and not prod.stock_quant_ids.filtered(lambda q: q.quantity > 0 and q.lot_id):
                vals['tracking'] = False
            prod.write(vals)
        else:
            vals['tracking'] = resolved_tracking
            prod = Product.create(vals)
        return prod

    p_snb = ensure_product('SNB-001', 'صنوبر', 550.0, tracking='lot', sale_ok=True)
    p_alm = ensure_product('ALM-002', 'لوز مقشر', 420.0, tracking='lot', sale_ok=True)
    p_pst = ensure_product('PST-003', 'فستق حلبي', 680.0, tracking='lot', sale_ok=True)
    p_rsn = ensure_product('RSN-004', 'زبيب جولدن', 280.0, tracking='lot', sale_ok=True)
    p_hny = ensure_product('HNY-005', 'عسل نحل طبيعي 1 كجم', 250.0, tracking=False, sale_ok=True)
    ensure_product('BAG-006', 'أكياس صنوبر - غير متاح للبيع', 120.0, tracking=False, sale_ok=False)

    def ensure_pricelist(name, items):
        pl = Pricelist.search([('name', '=', name), ('company_id', 'in', [company.id, False])], limit=1)
        if not pl:
            pl = Pricelist.create({'name': name, 'company_id': company.id, 'currency_id': company.currency_id.id})
        for prod, price in items:
            rule = pl.item_ids.filtered(lambda r: r.applied_on == '0_product_variant' and r.product_id == prod)[:1]
            if not rule:
                pl.write({
                    'item_ids': [Command.create({
                        'applied_on': '0_product_variant',
                        'product_id': prod.id,
                        'compute_price': 'fixed',
                        'fixed_price': price,
                    })]
                })
            else:
                rule.write({'compute_price': 'fixed', 'fixed_price': price})
        return pl

    pl_hyper = ensure_pricelist('قائمة أسعار الهايبر', [
        (p_snb, 500.0), (p_alm, 400.0), (p_pst, 650.0), (p_rsn, 280.0), (p_hny, 240.0),
    ])
    pl_wholesale = ensure_pricelist('قائمة أسعار الجملة', [
        (p_snb, 450.0), (p_alm, 380.0), (p_pst, 610.0), (p_rsn, 260.0), (p_hny, 220.0),
    ])

    def ensure_stock(warehouse, prod, target_qty, lot_name=None, days_to_expiry=None):
        lot = False
        if lot_name:
            lot = Lot.search([('name', '=', lot_name), ('product_id', '=', prod.id), ('company_id', '=', company.id)], limit=1)
            lot_vals = {'name': lot_name, 'product_id': prod.id, 'company_id': company.id}
            if days_to_expiry is not None and 'expiration_date' in Lot._fields:
                lot_vals['expiration_date'] = now + timedelta(days=days_to_expiry)
            if lot:
                lot.write(lot_vals)
            else:
                lot = Lot.create(lot_vals)
        domain = [('location_id', '=', warehouse.lot_stock_id.id), ('product_id', '=', prod.id)]
        domain.append(('lot_id', '=', lot.id) if lot else ('lot_id', '=', False))
        q = Quant.search(domain, limit=1)
        current_qty = q.quantity if q else 0.0
        if current_qty < target_qty:
            Quant.with_context(inventory_mode=True).create({
                'product_id': prod.id,
                'location_id': warehouse.lot_stock_id.id,
                'lot_id': lot.id if lot else False,
                'inventory_quantity': target_qty,
            }).action_apply_inventory()
        return lot

    lot_snb_soon = ensure_stock(wh_moh, p_snb, 20.0, 'SNB-FEFO-SOON', days_to_expiry=45)
    ensure_stock(wh_moh, p_snb, 35.0, 'SNB-FEFO-NEW', days_to_expiry=210)
    ensure_stock(wh_moh, p_alm, 30.0, 'ALM-LOT-2026', days_to_expiry=160)
    lot_pst_moh = ensure_stock(wh_moh, p_pst, 25.0, 'PST-LOT-2026', days_to_expiry=120)
    ensure_stock(wh_moh, p_hny, 36.0)
    ensure_stock(wh_fady, p_snb, 15.0, 'SNB-FADY-2026', days_to_expiry=190)
    ensure_stock(wh_ahm, p_snb, 18.0, 'SNB-AHM-2026', days_to_expiry=175)
    ensure_stock(wh_ahm, p_rsn, 14.0, 'RSN-AHM-2026', days_to_expiry=140)

    # ------------------------------------------------------------------
    # 5. Customers (Linked via Readonly rep_employee_id, No Odoo User)
    # ------------------------------------------------------------------
    Partner = env['res.partner'].sudo()

    def ensure_customer(name, phone, city, street, pricelist, credit_limit, owner_emp):
        p = Partner.search([('name', '=', name)], limit=1)
        vals = {
            'name': name,
            'phone': phone,
            'city': city,
            'street': street,
            'customer_rank': 1,
            'property_product_pricelist': pricelist.id,
            'credit_limit': credit_limit,
            'user_id': False,
            'rep_employee_id': owner_emp.id,
            'category_id': [Command.link(customer_tag.id)],
        }
        if 'customer_type' in Partner._fields:
            vals['customer_type'] = 'cash'
        if p:
            p.write(vals)
        else:
            p = Partner.create(vals)
        return p

    c_hyper = ensure_customer('هايبر تجريبي', '01011112222', 'القاهرة', 'شارع عباس العقاد - مدينة نصر', pl_hyper, 50000.0, emp_moh)
    c_noor = ensure_customer('أسواق النور', '01022223333', 'الجيزة', 'شارع الهرم - فيصل', pl_wholesale, 30000.0, emp_moh)
    c_wadi = ensure_customer('شركة الوادي للتجارة', '01033334444', 'الإسكندرية', 'طريق الحرية - سموحة', pl_wholesale, 40000.0, emp_ahm)
    ensure_customer('مترو تريد - حد ائتمان', '01044445555', 'القاهرة', 'المعادي - شارع 9', pl_hyper, 1000.0, emp_moh)

    # ------------------------------------------------------------------
    # 6. Transaction Coverage (Stamped with Readonly rep_employee_id)
    # ------------------------------------------------------------------
    SaleOrder = env['sale.order'].sudo()
    Payment = env['account.payment'].sudo()
    Move = env['account.move'].sudo()
    Picking = env['stock.picking'].sudo()
    uom_field = 'product_uom_id' if 'product_uom_id' in env['sale.order.line']._fields else 'product_uom'

    def make_so(ref, partner, rep_emp, wh, lines, confirm=True):
        existing = SaleOrder.search([('client_order_ref', '=', ref)], limit=1)
        if existing:
            existing.write({'rep_employee_id': rep_emp.id, 'user_id': False})
            if existing.picking_ids:
                existing.picking_ids.write({'rep_employee_id': rep_emp.id, 'user_id': False})
            if existing.invoice_ids:
                existing.invoice_ids.write({'rep_employee_id': rep_emp.id, 'invoice_user_id': False})
            return existing
        so_vals = {
            'client_order_ref': ref,
            'partner_id': partner.id,
            'pricelist_id': partner.property_product_pricelist.id,
            'warehouse_id': wh.id,
            'company_id': company.id,
            'user_id': False,
            'rep_employee_id': rep_emp.id,
            'order_line': [
                Command.create({'product_id': prod.id, 'product_uom_qty': qty, uom_field: prod.uom_id.id})
                for prod, qty in lines
            ],
        }
        if 'sales_person' in SaleOrder._fields:
            so_vals['sales_person'] = rep_emp.id
        so = SaleOrder.with_company(company).sudo().create(so_vals)
        if confirm:
            so.action_confirm()
        return so

    # 6a. Draft Quotation
    make_so('VOICE-QUOTE-001', c_hyper, emp_moh, wh_moh, [(p_snb, 2.0), (p_alm, 1.0)], confirm=False)

    # 6b. Confirmed Order with Ready Delivery
    make_so('VOICE-READY-DEL-001', c_hyper, emp_moh, wh_moh, [(p_snb, 5.0), (p_alm, 2.0)], confirm=True)

    # 6c. Partial Delivery + Backorder Created
    so_partial = make_so('VOICE-PARTIAL-BO-001', c_noor, emp_moh, wh_moh, [(p_snb, 4.0)], confirm=True)
    if so_partial.delivery_status == 'pending' and so_partial.picking_ids:
        pick = so_partial.picking_ids.filtered(lambda x: x.state not in ('done', 'cancel'))[:1]
        if pick:
            pick.write({'rep_employee_id': emp_moh.id})
            mv = pick.move_ids[:1]
            mv.move_line_ids.unlink()
            env['stock.move.line'].sudo().create({
                'picking_id': pick.id,
                'move_id': mv.id,
                'product_id': p_snb.id,
                'uom_id': p_snb.uom_id.id,
                'location_id': mv.location_id.id,
                'location_dest_id': mv.location_dest_id.id,
                'lot_id': lot_snb_soon.id,
                'quantity': 1.0,
                'picked': True,
            })
            pick.with_context(skip_sms=True, skip_backorder=True).button_validate()

    # 6d. Confirmed + Draft Invoice
    so_draft_inv = make_so('VOICE-INV-DRAFT-001', c_hyper, emp_moh, wh_moh, [(p_hny, 2.0)], confirm=True)
    if not so_draft_inv.invoice_ids:
        invs = so_draft_inv._create_invoices()
        invs.write({'rep_employee_id': emp_moh.id, 'invoice_user_id': False})

    # 6e. Confirmed + Delivered + Posted Unpaid Invoice
    so_posted_inv = make_so('VOICE-INV-POSTED-001', c_noor, emp_moh, wh_moh, [(p_pst, 2.0)], confirm=True)
    if so_posted_inv.picking_ids:
        for pk in so_posted_inv.picking_ids.filtered(lambda x: x.state not in ('done', 'cancel')):
            pk.write({'rep_employee_id': emp_moh.id})
            mv = pk.move_ids[:1]
            mv.move_line_ids.unlink()
            env['stock.move.line'].sudo().create({
                'picking_id': pk.id,
                'move_id': mv.id,
                'product_id': p_pst.id,
                'uom_id': p_pst.uom_id.id,
                'location_id': mv.location_id.id,
                'location_dest_id': mv.location_dest_id.id,
                'lot_id': lot_pst_moh.id,
                'quantity': 2.0,
                'picked': True,
            })
            pk.with_context(skip_sms=True).button_validate()
    if not so_posted_inv.invoice_ids:
        invs = so_posted_inv._create_invoices()
        invs.write({'rep_employee_id': emp_moh.id, 'salesperson_emp_id': emp_moh.id, 'invoice_user_id': False})
        invs.action_post()

    # 6f. Second Rep Order (Ahmed in REPA - tests supervisor ?employee_id= scope)
    make_so('VOICE-AHMED-SO-001', c_wadi, emp_ahm, wh_ahm, [(p_snb, 2.0), (p_rsn, 1.0)], confirm=True)

    # 6g. Customer Payments: Cash + Cheque
    cash_line = j_moh.inbound_payment_method_line_ids.filtered(lambda l: 'شيك' not in (l.name or ''))[:1]
    cheque_line = j_moh.inbound_payment_method_line_ids.filtered(lambda l: 'شيك' in (l.name or ''))[:1]

    p_cash = Payment.search([('memo', '=', 'VOICE-CASH-PAY-001')], limit=1)
    if p_cash:
        p_cash.write({'rep_employee_id': emp_moh.id})
    else:
        p_cash = Payment.with_company(company).sudo().create({
            'payment_type': 'inbound',
            'partner_type': 'customer',
            'partner_id': c_noor.id,
            'amount': 500.0,
            'journal_id': j_moh.id,
            'company_id': company.id,
            'date': today,
            'memo': 'VOICE-CASH-PAY-001',
            'payment_method_line_id': cash_line.id if cash_line else False,
            'is_cheque': False,
            'check_info': False,
            'rep_employee_id': emp_moh.id,
        })
        p_cash.action_post()

    p_chq = Payment.search([('memo', '=', 'VOICE-CHEQUE-PAY-001')], limit=1)
    if p_chq:
        p_chq.write({'rep_employee_id': emp_moh.id})
    else:
        p_chq = Payment.with_company(company).sudo().create({
            'payment_type': 'inbound',
            'partner_type': 'customer',
            'partner_id': c_hyper.id,
            'amount': 1500.0,
            'journal_id': j_moh.id,
            'company_id': company.id,
            'date': today,
            'memo': 'VOICE-CHEQUE-PAY-001',
            'payment_method_line_id': cheque_line.id if cheque_line else False,
            'is_cheque': True,
            'check_info': True,
            'due_date': today + timedelta(days=15),
            'check_number_info': 'CHK-5501',
            'bank_name': 'CIB Bank',
            'rep_employee_id': emp_moh.id,
        })
        p_chq.action_post()

    # 6h. Two-Step Returns: Draft Credit Note & Ready Return Picking
    cn = Move.search([('move_type', '=', 'out_refund'), ('invoice_origin', '=', 'VOICE-DRAFT-CN-001')], limit=1)
    if cn:
        cn.write({'rep_employee_id': emp_moh.id, 'salesperson_emp_id': emp_moh.id, 'invoice_user_id': False})
    else:
        Move.with_company(company).sudo().create({
            'move_type': 'out_refund',
            'partner_id': c_hyper.id,
            'company_id': company.id,
            'invoice_user_id': False,
            'rep_employee_id': emp_moh.id,
            'salesperson_emp_id': emp_moh.id,
            'invoice_date': today,
            'invoice_origin': 'VOICE-DRAFT-CN-001',
            'narration': 'مرتجع تجريبي مسودة للمراجعة المحاسبية',
            'invoice_line_ids': [Command.create({
                'product_id': p_snb.id,
                'name': p_snb.display_name,
                'quantity': 1.0,
                'price_unit': float(pl_hyper._get_product_price(p_snb, 1.0)),
                'tax_ids': [Command.set([vat_tax.id])] if vat_tax else [],
            })],
        })

    ret_type = wh_moh.ensure_customer_return_picking_type()
    rp = Picking.search([('origin', '=', 'VOICE-READY-RET-001'), ('picking_type_id', '=', ret_type.id)], limit=1)
    if rp:
        rp.write({'rep_employee_id': emp_moh.id, 'user_id': False})
    else:
        rp = Picking.with_company(company).sudo().create({
            'picking_type_id': ret_type.id,
            'partner_id': c_hyper.id,
            'user_id': False,
            'rep_employee_id': emp_moh.id,
            'location_id': ret_type.default_location_src_id.id,
            'location_dest_id': ret_type.default_location_dest_id.id,
            'origin': 'VOICE-READY-RET-001',
            'note': 'أذن مرتجع جاهز لاعتماد المخزن',
            'company_id': company.id,
        })
        mv = env['stock.move'].sudo().create({
            'picking_id': rp.id,
            'product_id': p_snb.id,
            'product_uom_qty': 1.0,
            'uom_id': p_snb.uom_id.id,
            'location_id': ret_type.default_location_src_id.id,
            'location_dest_id': ret_type.default_location_dest_id.id,
            'company_id': company.id,
        })
        env['stock.move.line'].sudo().create({
            'picking_id': rp.id,
            'move_id': mv.id,
            'product_id': p_snb.id,
            'uom_id': p_snb.uom_id.id,
            'location_id': ret_type.default_location_src_id.id,
            'location_dest_id': ret_type.default_location_dest_id.id,
            'lot_id': lot_snb_soon.id,
            'quantity': 1.0,
            'picked': False,
        })
        rp.action_confirm()

    env.cr.commit()
    print('SEED_13MIN_VOICE_OK')


run_seed(env)
