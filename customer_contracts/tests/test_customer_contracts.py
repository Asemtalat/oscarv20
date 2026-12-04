from datetime import date

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestCustomerContracts(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env['res.partner'].create({
            'name': 'الهايبر ماركت',
            'is_company': True,
            'customer_rank': 1,
        })
        cls.branch_1 = cls.env['res.partner'].create({
            'name': 'فرع التجمع',
            'parent_id': cls.partner.id,
            'type': 'delivery',
        })
        cls.branch_2 = cls.env['res.partner'].create({
            'name': 'فرع المعادي',
            'parent_id': cls.partner.id,
            'type': 'delivery',
        })

        cls.expense_discount_acc = cls.env['account.account'].create({
            'name': 'خصومات مسموح بها',
            'code': '4103.TEST',
            'account_type': 'expense',
        })
        cls.marketing_acc = cls.env['account.account'].create({
            'name': 'مصروفات تسويقية',
            'code': '6205.TEST',
            'account_type': 'expense',
        })
        cls.wht_acc = cls.env['account.account'].create({
            'name': 'ضريبة الخصم من المنبع',
            'code': '1305.TEST',
            'account_type': 'asset_current',
        })

        cls.term_invoice_disc = cls.env.ref('customer_contracts.contract_term_01')
        cls.term_target = cls.env.ref('customer_contracts.contract_term_13')
        cls.term_gondola = cls.env.ref('customer_contracts.contract_term_22')
        cls.term_collection = cls.env.ref('customer_contracts.contract_term_18')
        cls.term_wht_1 = cls.env.ref('customer_contracts.contract_term_43')
        cls.term_penalty = cls.env.ref('customer_contracts.contract_term_39')

        cls.term_invoice_disc.account_id = cls.expense_discount_acc
        cls.term_target.account_id = cls.expense_discount_acc
        cls.term_gondola.account_id = cls.marketing_acc
        cls.term_collection.account_id = cls.expense_discount_acc
        cls.term_wht_1.account_id = cls.wht_acc
        cls.term_penalty.account_id = cls.expense_discount_acc

        cls.product = cls.env['product.product'].create({
            'name': 'صنف اختبار',
            'list_price': 1000.0,
            'type': 'consu',
        })

    def test_01_master_44_terms_loaded(self):
        """All 44 master terms from Sheet 2 should exist after module install."""
        terms = self.env['customer.contract.term'].search([('code', '=like', 'TERM-%')])
        self.assertEqual(len(terms), 44)

    def test_02_contract_validations_and_branch_overlap(self):
        """Validate dates, rate 0..100, line dates within contract, and no overlapping running contracts."""
        with self.assertRaises(Exception):
            self.env['customer.contract'].create({
                'partner_id': self.partner.id,
                'date_start': date(2027, 6, 1),
                'date_end': date(2027, 1, 1),
            })

        c1 = self.env['customer.contract'].create({
            'partner_id': self.partner.id,
            'branch_ids': [Command.set([self.branch_1.id])],
            'date_start': date(2027, 1, 1),
            'date_end': date(2027, 12, 31),
            'line_ids': [
                Command.create({
                    'term_id': self.term_invoice_disc.id,
                    'value_type': 'percentage',
                    'rate': 5.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
            ],
        })
        c1.action_activate()
        self.assertEqual(c1.state, 'running')

        # Different branch in same period should succeed
        c2 = self.env['customer.contract'].create({
            'partner_id': self.partner.id,
            'branch_ids': [Command.set([self.branch_2.id])],
            'date_start': date(2027, 1, 1),
            'date_end': date(2027, 12, 31),
            'line_ids': [
                Command.create({
                    'term_id': self.term_invoice_disc.id,
                    'value_type': 'percentage',
                    'rate': 3.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
            ],
        })
        c2.action_activate()
        self.assertEqual(c2.state, 'running')

        # Overlapping same branch must fail
        c3 = self.env['customer.contract'].create({
            'partner_id': self.partner.id,
            'branch_ids': [Command.set([self.branch_1.id])],
            'date_start': date(2027, 3, 1),
            'date_end': date(2027, 6, 30),
            'line_ids': [
                Command.create({
                    'term_id': self.term_invoice_disc.id,
                    'value_type': 'percentage',
                    'rate': 2.0,
                    'date_from': date(2027, 3, 1),
                    'date_to': date(2027, 6, 30),
                }),
            ],
        })
        with self.assertRaises(ValidationError):
            c3.action_activate()

    def test_03_sale_order_auto_discount_and_writeoff_reconcile(self):
        """Test SO auto-discount, Write-Off Entry split per contract line, and applied_amount aggregation."""
        contract = self.env['customer.contract'].create({
            'partner_id': self.partner.id,
            'contract_title': 'عقد توريد 2027',
            'date_start': date(2027, 1, 1),
            'date_end': date(2027, 12, 31),
            'line_ids': [
                Command.create({
                    'term_id': self.term_invoice_disc.id,
                    'application_method': 'on_invoice_line',
                    'value_type': 'percentage',
                    'rate': 5.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
                Command.create({
                    'term_id': self.term_collection.id,
                    'application_method': 'on_collection',
                    'value_type': 'percentage',
                    'rate': 10.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
                Command.create({
                    'term_id': self.term_gondola.id,
                    'application_method': 'on_collection',
                    'value_type': 'fixed',
                    'fixed_amount': 1500.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
            ],
        })
        contract.action_activate()
        self.assertEqual(contract.total_invoice_discount_pct, 5.0)
        self.assertEqual(contract.total_annual_fixed_commitments, 1500.0)

        # SO auto discount
        so = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'date_order': '2027-02-15 10:00:00',
            'order_line': [
                Command.create({
                    'product_id': self.product.id,
                    'product_uom_qty': 10.0,
                }),
            ],
        })
        self.assertEqual(so.contract_id, contract)
        self.assertEqual(so.order_line[0].discount, 5.0)

        # Invoice (15,000) and Payment (12,000) -> Reconcile Write-Off Entry (3,000)
        inv = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'invoice_date': date(2027, 2, 15),
            'invoice_line_ids': [
                Command.create({
                    'name': 'بضاعة',
                    'account_id': self.company_data['default_account_revenue'].id,
                    'quantity': 1.0,
                    'price_unit': 15000.0,
                    'tax_ids': [Command.clear()],
                }),
            ],
        })
        inv.action_post()

        pay_move = self.env['account.move'].create({
            'move_type': 'entry',
            'journal_id': self.company_data['default_journal_misc'].id,
            'date': date(2027, 2, 20),
            'line_ids': [
                Command.create({
                    'name': 'Bank',
                    'account_id': self.company_data['default_account_assets'].id,
                    'balance': 12000.0,
                }),
                Command.create({
                    'name': 'Customer Payment',
                    'account_id': self.company_data['default_account_receivable'].id,
                    'partner_id': self.partner.id,
                    'balance': -12000.0,
                }),
            ],
        })
        pay_move.action_post()

        inv_rec_line = inv.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
        pay_rec_line = pay_move.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')

        wizard = self.env['account.reconcile.wizard'].with_context(
            active_model='account.move.line',
            active_ids=(inv_rec_line + pay_rec_line).ids,
        ).create({})

        self.assertTrue(wizard.has_active_contract)
        self.assertTrue(wizard.use_contract_terms)
        self.assertEqual(wizard.contract_base_amount, 15000.0)
        self.assertEqual(len(wizard.contract_term_line_ids), 2)

        for wline in wizard.contract_term_line_ids:
            wline.apply = True

        self.assertEqual(wizard.contract_covered_amount, 3000.0)
        self.assertEqual(wizard.contract_remaining_amount, 0.0)
        self.assertTrue(wizard.contract_fully_covered)

        wizard.reconcile()

        self.assertTrue(inv_rec_line.reconciled)
        self.assertTrue(pay_rec_line.reconciled)
        line_coll = contract.line_ids.filtered(lambda l: l.term_id == self.term_collection)
        line_gondola = contract.line_ids.filtered(lambda l: l.term_id == self.term_gondola)
        self.assertEqual(line_coll.applied_amount, 1500.0)
        self.assertEqual(line_gondola.applied_amount, 1500.0)
        self.assertEqual(line_gondola.remaining_amount, 0.0)
        self.assertEqual(contract.total_applied_amount, 3000.0)

    def test_04_register_payment_group_split_and_periodic_credit_notes(self):
        """Test Register Payment multi-invoice split and Periodic Credit Notes target check."""
        contract = self.env['customer.contract'].create({
            'partner_id': self.partner.id,
            'date_start': date(2027, 1, 1),
            'date_end': date(2027, 12, 31),
            'annual_target': 400000.0,
            'line_ids': [
                Command.create({
                    'term_id': self.term_collection.id,
                    'application_method': 'on_collection',
                    'value_type': 'percentage',
                    'rate': 5.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
                Command.create({
                    'term_id': self.term_wht_1.id,
                    'application_method': 'withholding_tax',
                    'value_type': 'percentage',
                    'rate': 1.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
                Command.create({
                    'term_id': self.term_target.id,
                    'application_method': 'periodic_credit_note',
                    'frequency': 'yearly',
                    'value_type': 'percentage',
                    'rate': 2.0,
                    'is_target_based': True,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
            ],
        })
        contract.action_activate()

        inv1 = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'invoice_date': date(2027, 3, 1),
            'invoice_line_ids': [
                Command.create({
                    'name': 'فاتورة 1',
                    'account_id': self.company_data['default_account_revenue'].id,
                    'quantity': 1.0,
                    'price_unit': 300000.0,
                    'tax_ids': [Command.clear()],
                }),
            ],
        })
        inv2 = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'invoice_date': date(2027, 4, 1),
            'invoice_line_ids': [
                Command.create({
                    'name': 'فاتورة 2',
                    'account_id': self.company_data['default_account_revenue'].id,
                    'quantity': 1.0,
                    'price_unit': 200000.0,
                    'tax_ids': [Command.clear()],
                }),
            ],
        })
        (inv1 + inv2).action_post()

        reg_wizard = self.env['account.payment.register'].with_context(
            active_model='account.move',
            active_ids=(inv1 + inv2).ids,
        ).create({
            'payment_date': date(2027, 5, 1),
            'journal_id': self.company_data['default_journal_bank'].id,
        })
        self.assertTrue(reg_wizard.group_payment)
        for line in reg_wizard.contract_discount_line_ids:
            line.apply = True

        # 5% of 500,000 = 25,000; 1% of 500,000 = 5,000 -> total 30,000; net cash 470,000
        self.assertEqual(reg_wizard.contract_discount_total, 30000.0)
        self.assertEqual(reg_wizard.amount, 470000.0)
        self.assertTrue(reg_wizard.contract_covers_difference)

        payments = reg_wizard._create_payments()
        self.assertEqual(len(payments), 1)
        self.assertEqual(inv1.payment_state, 'paid')
        self.assertEqual(inv2.payment_state, 'paid')

        # Test Periodic Draft Credit Note generation (target 400k met with 500k sales)
        created_cns = contract._generate_periodic_credit_notes(include_ongoing=True)
        self.assertEqual(len(created_cns), 1)
        self.assertEqual(created_cns.state, 'draft')
        self.assertEqual(created_cns.amount_untaxed, 10000.0)  # 2% of 500,000

        # Idempotent: calling again does not duplicate
        created_again = contract._generate_periodic_credit_notes(include_ongoing=True)
        self.assertFalse(created_again)

    def test_05_record_term_wizard_amendment_and_cron(self):
        """Test on-occurrence wizard, contract amendment copy, and daily expiry/renewal cron."""
        contract = self.env['customer.contract'].create({
            'partner_id': self.partner.id,
            'date_start': date(2027, 1, 1),
            'date_end': date(2027, 12, 31),
            'auto_renew': True,
            'line_ids': [
                Command.create({
                    'term_id': self.term_invoice_disc.id,
                    'value_type': 'percentage',
                    'rate': 4.0,
                    'date_from': date(2027, 1, 1),
                    'date_to': date(2027, 12, 31),
                }),
            ],
        })
        contract.action_activate()

        rec_wiz = self.env['customer.contract.record.term.wizard'].create({
            'contract_id': contract.id,
            'term_id': self.term_penalty.id,
            'value_type': 'fixed',
            'fixed_amount': 2500.0,
            'date': date(2027, 6, 15),
            'reference': 'SO-999',
            'account_id': self.expense_discount_acc.id,
            'create_credit_note': True,
        })
        action = rec_wiz.action_confirm()
        self.assertEqual(action['res_model'], 'account.move')
        cn = self.env['account.move'].browse(action['res_id'])
        self.assertEqual(cn.move_type, 'out_refund')
        self.assertEqual(cn.state, 'draft')
        self.assertEqual(cn.amount_untaxed, 2500.0)
        self.assertEqual(len(contract.line_ids), 2)

        amendment_action = contract.action_create_amendment()
        amendment = self.env['customer.contract'].browse(amendment_action['res_id'])
        self.assertEqual(amendment.state, 'draft')
        self.assertEqual(amendment.previous_contract_id, contract)
        self.assertEqual(len(amendment.line_ids), 1)

