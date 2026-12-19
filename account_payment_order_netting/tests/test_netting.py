# Copyright 2026 Akretion
# @author Guillaume MASSON <guillaume.masson@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date, timedelta
from unittest.mock import patch

from freezegun import freeze_time

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import NettingAccountantCommon

TODAY = date(2026, 1, 15)


@freeze_time("2026-01-15 12:00:00")
@tagged("-at_install", "post_install")
class TestNetting(NettingAccountantCommon):
    def test_positive_group(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        self._confirm(order)
        self.assertRecordValues(order.payment_ids, [{"amount": 700}])
        self._upload(order)
        payment = order.payment_ids
        self.assertRecordValues(
            payment.move_id.line_ids.sorted("balance"),
            [
                {"account_id": self.outstanding_account.id, "balance": -700},
                {"account_id": self.receivable_account.id, "balance": -300},
                {"account_id": self.payable_account.id, "balance": 1000},
            ],
        )
        self.assertRecordValues(
            self._open_line(invoice) | self._open_line(customer_invoice),
            [{"reconciled": True}, {"reconciled": True}],
        )
        self.assertTrue(payment.is_reconciled)

    def test_netted_lines_take_supplier_invoice_bank(self):
        invoice = self._create_invoice("in_invoice", 1000)
        invoice.button_draft()
        invoice.partner_bank_id = self.bank_b
        invoice.action_post()
        customer_invoice = self._create_invoice("out_invoice", 300)
        debit_entry = self._create_debit_entry(self.receivable_account, 200)
        order = self._create_order(
            self._open_line(customer_invoice)
            | self._open_line(debit_entry)
            | self._open_line(invoice)
        )
        self.assertEqual(order.payment_line_ids.partner_bank_id, self.bank_b)

    def test_netted_line_without_supplier_invoice_takes_order_company_bank(self):
        self.bank_a.company_id = (
            self.env["res.company"].sudo().create({"name": "Other company"})
        )
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(self._open_line(customer_invoice))
        self.assertEqual(order.payment_line_ids.partner_bank_id, self.bank_b)

    def test_supplier_refund(self):
        invoice = self._create_invoice("in_invoice", 1000)
        refund = self._create_invoice("in_refund", 200)
        order = self._create_order(self._open_line(invoice) | self._open_line(refund))
        self._upload(order)
        payment = order.payment_ids
        self.assertEqual(payment.partner_bank_id, self.bank_a)
        self.assertRecordValues(
            payment.move_id.line_ids.sorted("balance"),
            [
                {"account_id": self.outstanding_account.id, "balance": -800},
                {"account_id": self.payable_account.id, "balance": -200},
                {"account_id": self.payable_account.id, "balance": 1000},
            ],
        )
        self.assertRecordValues(
            invoice | refund,
            [{"amount_residual": 0}, {"amount_residual": 0}],
        )
        self.assertTrue(payment.is_reconciled)

    def test_debit_entry_any_reconcilable_account(self):
        dividend_account = (
            self.env["account.account"]
            .sudo()
            .create(
                {
                    "name": "Dividends due",
                    "code": "451100",
                    "user_type_id": self.env.ref(
                        "account.data_account_type_current_assets"
                    ).id,
                    "reconcile": True,
                }
            )
        )
        invoice = self._create_invoice("in_invoice", 1000)
        dividend = self._create_debit_entry(dividend_account, 400)
        order = self._create_order(self._open_line(invoice) | self._open_line(dividend))
        self._upload(order)
        payment = order.payment_ids
        self.assertRecordValues(
            payment.move_id.line_ids.sorted("balance"),
            [
                {"account_id": self.outstanding_account.id, "balance": -600},
                {"account_id": dividend_account.id, "balance": -400},
                {"account_id": self.payable_account.id, "balance": 1000},
            ],
        )
        self.assertRecordValues(
            self._open_line(invoice) | self._open_line(dividend),
            [{"reconciled": True}, {"reconciled": True}],
        )
        self.assertTrue(payment.is_reconciled)

    def test_negative_group_refused(self):
        invoice = self._create_invoice("in_invoice", 100)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        order.payment_line_ids.partner_bank_id = self.bank_a
        with self.assertRaisesRegex(UserError, "Netting Partner.*FR7600001"):
            self._confirm(order)

    def test_negative_bank_account_group_refused(self):
        invoice = self._create_invoice("in_invoice", 1000)
        other_invoice = self._create_invoice("in_invoice", 100)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(self._open_line(invoice))
        order.payment_line_ids.partner_bank_id = self.bank_a
        self._open_line(other_invoice).create_payment_line_from_move_line(
            order
        ).partner_bank_id = self.bank_b
        self._open_line(customer_invoice).create_payment_line_from_move_line(
            order
        ).partner_bank_id = self.bank_b
        with self.assertRaisesRegex(
            UserError, "Netting Partner.*FR7600002.*bank account of its negative"
        ):
            self._confirm(order)

    def test_negative_line_aligned_on_positive_lines_bank(self):
        customer_invoice = self._create_invoice("out_invoice", 300)
        invoice = self._create_invoice("in_invoice", 1000)
        invoice.button_draft()
        invoice.partner_bank_id = self.bank_b
        invoice.action_post()
        order = self._create_order(self._open_line(customer_invoice))
        self._open_line(invoice).create_payment_line_from_move_line(order)
        self._confirm(order)
        self.assertEqual(order.payment_line_ids.partner_bank_id, self.bank_b)
        self.assertRecordValues(
            order.payment_ids, [{"amount": 700, "partner_bank_id": self.bank_b.id}]
        )

    def test_partial_line(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        order.payment_line_ids.filtered(
            lambda line: line.amount_currency < 0
        ).amount_currency = -100
        self._upload(order)
        self.assertRecordValues(order.payment_ids, [{"amount": 900}])
        self.assertRecordValues(
            invoice | customer_invoice,
            [{"amount_residual": 0}, {"amount_residual": 200}],
        )
        self.assertTrue(order.payment_ids.is_reconciled)

    def test_partial_reconcile_pairs_debit_with_credit(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        invoice_line = self._open_line(invoice)
        customer_line = self._open_line(customer_invoice)
        order = self._create_order(invoice_line | customer_line)
        payable_payline, receivable_payline = order.payment_line_ids.sorted(
            "amount_currency", reverse=True
        )
        payable_payline.amount_currency = 600
        receivable_payline.amount_currency = -100
        self._upload(order)
        self.assertRecordValues(invoice_line.matched_debit_ids, [{"amount": 600}])
        self.assertEqual(invoice_line.matched_debit_ids.debit_move_id.balance, 600)
        self.assertRecordValues(customer_line.matched_credit_ids, [{"amount": 100}])
        self.assertEqual(customer_line.matched_credit_ids.credit_move_id.balance, -100)
        self.assertRecordValues(
            invoice | customer_invoice,
            [{"amount_residual": 400}, {"amount_residual": 200}],
        )

    def _create_other_payable(self):
        return (
            self.env["account.account"]
            .sudo()
            .create(
                {
                    "name": "Other payable",
                    "code": "401199",
                    "user_type_id": self.env.ref(
                        "account.data_account_type_payable"
                    ).id,
                    "reconcile": True,
                }
            )
        )

    def test_group_ignores_account_and_date(self):
        invoice = self._create_invoice(
            "in_invoice", 1000, date_due=TODAY + timedelta(days=10)
        )
        other_invoice = self._create_invoice(
            "in_invoice",
            500,
            date_due=TODAY + timedelta(days=20),
            open_account=self._create_other_payable(),
        )
        customer_invoice = self._create_invoice("out_invoice", 200)
        order = self._create_order(
            self._open_line(invoice)
            | self._open_line(other_invoice)
            | self._open_line(customer_invoice)
        )
        order.date_prefered = "due"
        self._confirm(order)
        self.assertRecordValues(
            order.payment_ids, [{"amount": 1300, "date": TODAY + timedelta(days=10)}]
        )

    def test_flagged_method_line_without_negative_line(self):
        other_payable = self._create_other_payable()
        invoice = self._create_invoice(
            "in_invoice", 1000, date_due=TODAY + timedelta(days=10)
        )
        other_account_invoice = self._create_invoice(
            "in_invoice",
            500,
            date_due=TODAY + timedelta(days=10),
            open_account=other_payable,
        )
        later_invoice = self._create_invoice(
            "in_invoice", 200, date_due=TODAY + timedelta(days=20)
        )
        order = self._create_order(
            self._open_line(invoice)
            | self._open_line(other_account_invoice)
            | self._open_line(later_invoice)
        )
        order.date_prefered = "due"
        self._confirm(order)
        self.assertFalse(order.netting)
        self.assertRecordValues(
            order.payment_ids.sorted("amount"),
            [
                {"amount": 200, "payment_line_date": TODAY + timedelta(days=20)},
                {"amount": 500, "payment_line_date": TODAY + timedelta(days=10)},
                {"amount": 1000, "payment_line_date": TODAY + timedelta(days=10)},
            ],
        )

    def test_group_without_negative_line_keeps_standard_date(self):
        other_partner = self.env["res.partner"].create(
            {
                "name": "Other Partner",
                "bank_ids": [(0, 0, {"acc_number": "FR7600004"})],
            }
        )
        invoice = self._create_invoice(
            "in_invoice", 1000, date_due=TODAY + timedelta(days=20)
        )
        customer_invoice = self._create_invoice("out_invoice", 300)
        other_invoice = self._create_invoice(
            "in_invoice",
            400,
            partner=other_partner,
            date_due=TODAY + timedelta(days=10),
        )
        order = self._create_order(
            self._open_line(invoice)
            | self._open_line(customer_invoice)
            | self._open_line(other_invoice)
        )
        order.date_prefered = "due"
        self._confirm(order)
        self.assertTrue(order.netting)
        self.assertRecordValues(
            order.payment_ids.sorted("amount"),
            [
                {
                    "amount": 400,
                    "date": TODAY,
                    "payment_line_date": TODAY + timedelta(days=10),
                },
                {
                    "amount": 700,
                    "date": TODAY + timedelta(days=20),
                    "payment_line_date": TODAY + timedelta(days=20),
                },
            ],
        )

    def test_has_negative_line(self):
        invoice = self._create_invoice("in_invoice", 1000)
        order = self._create_order(self._open_line(invoice))
        self.assertFalse(order.has_negative_line)
        customer_invoice = self._create_invoice("out_invoice", 300)
        self._open_line(customer_invoice).create_payment_line_from_move_line(order)
        self.assertTrue(order.has_negative_line)

    def test_due_mode_netted_group_never_in_past(self):
        overdue_invoice = self._create_invoice(
            "in_invoice", 1000, date_due=TODAY - timedelta(days=10)
        )
        later_invoice = self._create_invoice(
            "in_invoice", 500, date_due=TODAY + timedelta(days=20)
        )
        customer_invoice = self._create_invoice(
            "out_invoice", 300, date_due=TODAY - timedelta(days=30)
        )
        order = self._create_order(
            self._open_line(overdue_invoice)
            | self._open_line(later_invoice)
            | self._open_line(customer_invoice)
        )
        order.date_prefered = "due"
        self._confirm(order)
        self.assertRecordValues(order.payment_ids, [{"amount": 1200, "date": TODAY}])

    def test_method_line_unflagged_after_confirm(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        self._confirm(order)
        self.netting_mode.netting = False
        self._upload(order)
        self.assertTrue(order.netting)
        self.assertRecordValues(
            order.payment_ids.move_id.line_ids.sorted("balance"),
            [
                {"account_id": self.outstanding_account.id, "balance": -700},
                {"account_id": self.receivable_account.id, "balance": -300},
                {"account_id": self.payable_account.id, "balance": 1000},
            ],
        )
        self.assertRecordValues(
            invoice | customer_invoice,
            [{"amount_residual": 0}, {"amount_residual": 0}],
        )
        order.action_cancel()
        order.cancel2draft()
        self.assertFalse(order.netting)

    def test_fixed_date_is_payment_date(self):
        scheduled = TODAY + timedelta(days=5)
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        order.write({"date_prefered": "fixed", "date_scheduled": scheduled})
        self._confirm(order)
        self.assertRecordValues(order.payment_ids, [{"date": scheduled}])

    def test_structured_reference_refused(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        field = order.payment_line_ids._fields["communication_type"]
        with patch.object(field, "selection", [("structured", "Structured")]):
            order.payment_line_ids.communication_type = "structured"
            with self.assertRaisesRegex(UserError, "structured reference"):
                self._confirm(order)

    def test_sorted_by_amount_desc(self):
        customer_invoice = self._create_invoice("out_invoice", 300)
        small_invoice = self._create_invoice("in_invoice", 200)
        invoice = self._create_invoice("in_invoice", 1000)
        order = self._create_order(
            self._open_line(customer_invoice)
            | self._open_line(small_invoice)
            | self._open_line(invoice)
        )
        self._confirm(order)
        communication = {
            line.move_line_id.move_id: line.communication
            for line in order.payment_line_ids
        }
        self.assertRecordValues(
            order.payment_ids,
            [
                {
                    "amount": 900,
                    "partner_type": "supplier",
                    "destination_account_id": self.payable_account.id,
                    "payment_reference": " - ".join(
                        [
                            communication[invoice],
                            communication[small_invoice],
                            communication[customer_invoice],
                        ]
                    ),
                }
            ],
        )

    def test_cancel_and_redo(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        self._upload(order)
        move = order.payment_ids.move_id
        order.action_cancel()
        self.assertTrue(not move.exists() or move.state == "cancel")
        self.assertRecordValues(
            invoice | customer_invoice,
            [{"amount_residual": 1000}, {"amount_residual": 300}],
        )
        order.cancel2draft()
        self._upload(order)
        self.assertRecordValues(
            invoice | customer_invoice,
            [{"amount_residual": 0}, {"amount_residual": 0}],
        )

    def test_mode_without_netting(self):
        mode = self.netting_mode.copy({"name": "Plain transfer", "netting": False})
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice), mode=mode
        )
        with self.assertRaisesRegex(UserError, "negative or null"):
            self._confirm(order)

    def test_mode_without_netting_groups_by_account(self):
        mode = self.netting_mode.copy({"name": "Plain transfer", "netting": False})
        invoice = self._create_invoice("in_invoice", 1000)
        other_invoice = self._create_invoice(
            "in_invoice", 500, open_account=self._create_other_payable()
        )
        order = self._create_order(
            self._open_line(invoice) | self._open_line(other_invoice), mode=mode
        )
        self._confirm(order)
        self.assertEqual(sorted(order.payment_ids.mapped("amount")), [500, 1000])

    def test_negative_line_eligibility(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        payable_line, receivable_line = order.payment_line_ids.sorted(
            "amount_currency", reverse=True
        )
        with self.assertRaisesRegex(ValidationError, "residual"):
            receivable_line.amount_currency = -400
        with self.assertRaisesRegex(ValidationError, "debit"):
            payable_line.amount_currency = -100
        with self.assertRaisesRegex(ValidationError, "debit"):
            self.env["account.payment.line"].create(
                {
                    "order_id": order.id,
                    "partner_id": self.partner.id,
                    "communication": "Manual",
                    "amount_currency": -50,
                }
            )

    def test_negative_line_other_partner_refused(self):
        other_partner = self.env["res.partner"].create({"name": "Other"})
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice(
            "out_invoice", 300, partner=other_partner
        )
        order = self._create_order(self._open_line(invoice))
        with self.assertRaisesRegex(ValidationError, "of its partner"):
            self.env["account.payment.line"].create(
                {
                    "order_id": order.id,
                    "partner_id": self.partner.id,
                    "move_line_id": self._open_line(customer_invoice).id,
                    "communication": "Other partner",
                    "amount_currency": -300,
                }
            )

    def test_negative_line_without_partner_refused(self):
        invoice = self._create_invoice("in_invoice", 1000)
        entry = self._create_debit_entry(self.receivable_account, 300)
        move_line = self._open_line(entry)
        entry.button_draft()
        move_line.partner_id = False
        entry.action_post()
        order = self._create_order(self._open_line(invoice))
        with self.assertRaisesRegex(ValidationError, "of its partner"):
            self.env["account.payment.line"].create(
                {
                    "order_id": order.id,
                    "partner_id": self.partner.id,
                    "move_line_id": move_line.id,
                    "communication": "No partner",
                    "amount_currency": -300,
                }
            )

    def test_negative_line_on_outstanding_account_refused(self):
        self.outstanding_account.sudo().reconcile = True
        invoice = self._create_invoice("in_invoice", 1000)
        entry = self._create_debit_entry(self.outstanding_account, 300)
        order = self._create_order(self._open_line(invoice))
        with self.assertRaisesRegex(ValidationError, "liquidity account"):
            self._open_line(entry).create_payment_line_from_move_line(order)

    def test_two_lines_on_one_debit_over_residual_refused(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        customer_line = self._open_line(customer_invoice)
        order = self._create_order(self._open_line(invoice) | customer_line)
        with self.assertRaisesRegex(ValidationError, "residual"):
            customer_line.create_payment_line_from_move_line(order)

    def _reduce_residual(self, invoice_line, amount):
        entry = self.env["account.move"].create(
            {
                "move_type": "entry",
                "journal_id": self.company_data["default_journal_misc"].id,
                "line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Credit",
                            "account_id": invoice_line.account_id.id,
                            "partner_id": invoice_line.partner_id.id,
                            "credit": amount,
                        },
                    ),
                    (
                        0,
                        0,
                        {
                            "name": "Debit",
                            "account_id": self.company_data[
                                "default_account_revenue"
                            ].id,
                            "debit": amount,
                        },
                    ),
                ],
            }
        )
        entry.action_post()
        (self._open_line(entry) | invoice_line).reconcile()

    def test_residual_checked_at_confirm(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        customer_line = self._open_line(customer_invoice)
        order = self._create_order(self._open_line(invoice) | customer_line)
        self._reduce_residual(customer_line, 100)
        with self.assertRaisesRegex(UserError, "residual"):
            self._confirm(order)

    def test_residual_checked_at_upload(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        customer_line = self._open_line(customer_invoice)
        order = self._create_order(self._open_line(invoice) | customer_line)
        self._confirm(order)
        self._reduce_residual(customer_line, 100)
        with self.assertRaisesRegex(UserError, "residual"):
            self._upload(order)

    def test_foreign_currency_rounding_on_liquidity_line(self):
        currency = self.currency_data["currency"]
        invoice = self._create_invoice("in_invoice", 10.01, currency=currency)
        other_invoice = self._create_invoice("in_invoice", 12.01, currency=currency)
        customer_invoice = self._create_invoice("out_invoice", 4, currency=currency)
        order = self._create_order(
            self._open_line(invoice)
            | self._open_line(other_invoice)
            | self._open_line(customer_invoice)
        )
        self._upload(order)
        self.assertRecordValues(order.payment_ids, [{"amount": 18.02}])
        self.assertRecordValues(
            order.payment_ids.move_id.line_ids.sorted("balance"),
            [
                {
                    "account_id": self.outstanding_account.id,
                    "amount_currency": -18.02,
                    "balance": -9.02,
                },
                {
                    "account_id": self.receivable_account.id,
                    "amount_currency": -4,
                    "balance": -2,
                },
                {
                    "account_id": self.payable_account.id,
                    "amount_currency": 10.01,
                    "balance": 5.01,
                },
                {
                    "account_id": self.payable_account.id,
                    "amount_currency": 12.01,
                    "balance": 6.01,
                },
            ],
        )
        self.assertRecordValues(
            invoice | other_invoice | customer_invoice,
            [{"amount_residual": 0}, {"amount_residual": 0}, {"amount_residual": 0}],
        )

    def test_payment_move_created_at_confirm(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        invoice_line = self._open_line(invoice)
        customer_line = self._open_line(customer_invoice)
        order = self._create_order(invoice_line | customer_line)
        self._confirm(order)
        move = order.payment_ids.move_id
        self.assertEqual(move.state, "draft")
        self.assertRecordValues(
            move.line_ids.sorted("balance"),
            [
                {"account_id": self.outstanding_account.id, "balance": -700},
                {
                    "account_id": self.receivable_account.id,
                    "balance": -300,
                    "name": order.payment_line_ids.filtered(
                        lambda line: line.move_line_id == customer_line
                    ).communication,
                },
                {
                    "account_id": self.payable_account.id,
                    "balance": 1000,
                    "name": order.payment_line_ids.filtered(
                        lambda line: line.move_line_id == invoice_line
                    ).communication,
                },
            ],
        )
        self.assertFalse(order.payment_ids.is_reconciled)

    def test_payment_synchronized_field_write_refused(self):
        invoice = self._create_invoice("in_invoice", 1000)
        customer_invoice = self._create_invoice("out_invoice", 300)
        order = self._create_order(
            self._open_line(invoice) | self._open_line(customer_invoice)
        )
        self._confirm(order)
        payment = order.payment_ids
        move_lines = payment.move_id.line_ids
        with self.assertRaisesRegex(UserError, "nets several"):
            payment.amount = 500
        self._upload(order)
        with self.assertRaisesRegex(UserError, "nets several"):
            payment.payment_reference = "Edited"
        payment.move_id.button_draft()
        with self.assertRaisesRegex(UserError, "nets several"):
            payment.amount = 500
        self.assertEqual(payment.move_id.line_ids, move_lines)
        order.action_cancel()
        self.assertRecordValues(
            invoice | customer_invoice,
            [{"amount_residual": 1000}, {"amount_residual": 300}],
        )

    def test_netting_requires_group_lines(self):
        with self.assertRaises(AccessError):
            self.netting_mode.with_env(self.env).group_lines = False
        mode = self.netting_mode.sudo()
        with self.assertRaisesRegex(ValidationError, "without grouping"):
            mode.group_lines = False
        with self.assertRaisesRegex(ValidationError, "without grouping"):
            mode.copy({"name": "Ungrouped", "group_lines": False})
