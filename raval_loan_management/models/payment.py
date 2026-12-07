# -*- coding: utf-8 -*-

from odoo import fields, models

class AccountPayment(models.Model):
    _inherit = 'account.payment'

    is_loan = fields.Boolean(
        string="سلفة",
        default=False,
        tracking=True,
        copy=False,
        help="Indicates whether this payment is for an employee loan.",
    )
    loan_line_id = fields.Many2one(
        'hr.loan.line',
        string="Loan Line",
        copy=False,
        help="Related Loan Installment",
    )
    loan_id = fields.Many2one(
        'hr.loan',
        string="Loan",
        copy=False,
        help="Related Loan",
    )

    def _sync_loan_state(self):
        """Sync linked hr.loan document state when the loan payment state changes."""
        for payment in self.filtered('loan_id'):
            loan = payment.loan_id.sudo()
            if payment.state in ('paid', 'reconciled') and loan.state == 'approve':
                loan.write({'state': 'paid'})
            elif payment.state in ('draft', 'canceled', 'rejected') and loan.state == 'paid':
                loan.write({'state': 'approve'})

    def write(self, vals):
        res = super().write(vals)
        if 'state' in vals:
            self._sync_loan_state()
        return res
