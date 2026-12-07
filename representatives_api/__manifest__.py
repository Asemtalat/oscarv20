# -*- coding: utf-8 -*-
{
    'name': 'Representatives Mobile API & Extensions',
    'summary': 'Odoo 20 backend extensions and REST API for the Representatives Mobile App.',
    'version': '20.0.1.0.0',
    'category': 'Sales/Sales',
    'author': 'Oscar V20',
    'license': 'LGPL-3',
    'depends': [
        'healthy_api',
        'hr',
        'sale_management',
        'sale_stock',
        'stock',
        'product_expiry',
        'account',
        'payment_cheque_management',
        'check_info',
        'raval_sale_order',
        'raval_contact_type_and_limit',
    ],
    'data': [
        'views/hr_employee_views.xml',
        'views/stock_warehouse_views.xml',
        'views/res_users_views.xml',
    ],
    'installable': True,
    'application': False,
}
