# -*- coding: utf-8 -*-
from odoo import api, models
from odoo.tools import SQL


class AccountPartnerLedgerReportHandler(models.AbstractModel):
    _inherit = 'account.partner.ledger.report.handler'

    def _custom_options_initializer(self, report, options, previous_options):
        super()._custom_options_initializer(report, options, previous_options=previous_options)

        column_labels = {col.get('expression_label') for col in options.get('columns', [])}
        has_sub_partner = 'sub_partner_name' in column_labels
        has_customer_branch = 'customer_branch_name' in column_labels
        previous_options = previous_options or {}

        if has_sub_partner:
            previous_sub_partner_ids = previous_options.get('sub_partner_ids') or []
            selected_sub_partner_ids = [int(pid) for pid in previous_sub_partner_ids]
            selected_sub_partners = (
                self.env['res.partner'].with_context(active_test=False).search([('id', 'in', selected_sub_partner_ids)])
                if selected_sub_partner_ids else self.env['res.partner']
            )
            options['sub_partner_ids'] = selected_sub_partners.ids
            options['selected_sub_partner_ids'] = selected_sub_partners.mapped('display_name')

        if has_customer_branch:
            previous_branch_ids = previous_options.get('customer_branch_ids') or []
            selected_branch_ids = [int(bid) for bid in previous_branch_ids]
            selected_branches = (
                self.env['customer.branch'].with_context(active_test=False).search([('id', 'in', selected_branch_ids)])
                if selected_branch_ids else self.env['customer.branch']
            )
            options['customer_branch_ids'] = selected_branches.ids
            options['selected_customer_branch_ids'] = selected_branches.mapped('display_name')

        if has_sub_partner or has_customer_branch:
            options.setdefault('custom_display_config', {}).setdefault('components', {})[
                'AccountReportFilters'
            ] = 'PartnerLedgerCustomerFilters'

    @api.model
    def _get_subformulas_rules(self):
        rules = super()._get_subformulas_rules()
        rules.update({
            'sub_partner_name': {
                'to_sql': lambda query: SQL(
                    "(SELECT rp.name FROM account_move am "
                    "JOIN res_partner rp ON rp.id = am.partner_id "
                    "WHERE am.id = %s)",
                    query.table.move_id,
                ),
            },
            'customer_branch_name': {
                'to_sql': lambda query: SQL(
                    "(SELECT cb.name FROM account_move am "
                    "JOIN customer_branch cb ON cb.id = am.customer_branch_id "
                    "WHERE am.id = %s)",
                    query.table.move_id,
                ),
            },
        })
        return rules

    @api.model
    def open_journal_items(self, options, params):
        action = super().open_journal_items(options, params)
        extra_domain = []
        if sub_partner_ids := options.get('sub_partner_ids'):
            extra_domain.append(('move_id.partner_id', 'in', [int(pid) for pid in sub_partner_ids]))
        if branch_ids := options.get('customer_branch_ids'):
            extra_domain.append(('move_id.customer_branch_id', 'in', [int(bid) for bid in branch_ids]))
        if extra_domain:
            action['domain'] = list(action.get('domain') or []) + extra_domain
        return action


class AccountReport(models.Model):
    _inherit = 'account.report'

    def _get_report_query(self, options, date_scope, domain=None, cta_date_to=None):
        query = super()._get_report_query(options, date_scope, domain=domain, cta_date_to=cta_date_to)
        if not options.get('compute_budget'):
            sub_partner_ids = options.get('sub_partner_ids')
            customer_branch_ids = options.get('customer_branch_ids')
            if sub_partner_ids or customer_branch_ids:
                conditions = [SQL("am.id = %s", query.table.move_id)]
                if sub_partner_ids:
                    conditions.append(SQL("am.partner_id IN %s", tuple(int(pid) for pid in sub_partner_ids)))
                if customer_branch_ids:
                    conditions.append(SQL("am.customer_branch_id IN %s", tuple(int(bid) for bid in customer_branch_ids)))
                query.add_where(SQL(
                    "EXISTS (SELECT 1 FROM account_move am WHERE %s)",
                    SQL(" AND ").join(conditions),
                ))
        return query

    def _inject_report_options_into_xlsx_sheet(self, options, sheet, y_offset, options_to_print=None):
        y_offset = super()._inject_report_options_into_xlsx_sheet(
            options, sheet, y_offset, options_to_print=options_to_print,
        )

        def write_filter_lines(filter_title, filter_lines, current_y):
            sheet.write(current_y, 0, filter_title)
            for line in filter_lines:
                sheet.write(current_y, 1, line)
                current_y += 1
            return current_y

        def should_print_option(option_key):
            return not options_to_print or option_key in options_to_print

        if should_print_option('selected_sub_partner_ids') and (names := options.get('selected_sub_partner_ids')):
            y_offset = write_filter_lines(self.env._("العميل الفرعي / Contact"), names, y_offset)

        if should_print_option('selected_customer_branch_ids') and (names := options.get('selected_customer_branch_ids')):
            y_offset = write_filter_lines(self.env._("الفرع / المنفذ"), names, y_offset)

        return y_offset


class AccountReportSnapshot(models.Model):
    _inherit = 'account.report.snapshot'

    @api.model
    def _get_option_keys_to_remove_for_snapshot(self, options):
        return super()._get_option_keys_to_remove_for_snapshot(options) | {
            'sub_partner_ids',
            'selected_sub_partner_ids',
            'customer_branch_ids',
            'selected_customer_branch_ids',
        }

    @api.model
    def _snapshot_forbidden(self, options):
        return super()._snapshot_forbidden(options) or bool(
            options.get('sub_partner_ids') or options.get('customer_branch_ids')
        )
