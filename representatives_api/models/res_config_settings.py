# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    representatives_api_user_id = fields.Many2one(
        'res.users',
        string='Shared Mobile App User',
        domain="[('share', '=', False), ('active', '=', True)]",
        config_parameter='representatives_api.shared_app_user_id',
        help='Odoo user assigned to records created through the Representatives mobile API. '
             'Individual employee attribution is stored separately on each record.',
    )
