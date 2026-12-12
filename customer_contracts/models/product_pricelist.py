from odoo import fields, models


class ProductPricelist(models.Model):
    _inherit = 'product.pricelist'

    is_offer = fields.Boolean(
        string='عرض',
        default=False,
        help='عند تفعيل هذا الخيار تظهر قائمة الأسعار للمناديب وعند إنشاء أوامر البيع بجانب القائمة الافتراضية للعميل.',
    )

