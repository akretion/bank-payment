# Copyright 2026 Akretion
# @author Guillaume MASSON <guillaume.masson@akretion.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AccountPaymentOrder(models.Model):
    _inherit = "account.payment.order"

    netting = fields.Boolean(
        readonly=True,
        copy=False,
        help="Set at confirmation when the payment mode allows netting "
        "and the order has a negative line.",
    )
    netting_move_ids = fields.One2many(
        comodel_name="account.move",
        inverse_name="netting_payment_order_id",
        string="Net-Zero Entries",
        readonly=True,
    )
    netting_move_count = fields.Integer(compute="_compute_netting_move_count")
    has_negative_line = fields.Boolean(compute="_compute_has_negative_line")
    payment_mode_netting = fields.Boolean(
        string="Payment Mode Netting",
        related="payment_mode_id.netting",
    )

    @api.depends("netting_move_ids")
    def _compute_netting_move_count(self):
        for order in self:
            order.netting_move_count = len(order.netting_move_ids)

    @api.depends("payment_line_ids.amount_currency", "payment_line_ids.currency_id")
    def _compute_has_negative_line(self):
        for order in self:
            order.has_negative_line = bool(order.payment_line_ids._filter_negative())

    def draft2open(self):
        for order in self:
            netting = order.payment_mode_id.netting and order.has_negative_line
            if order.netting != netting:
                order.with_context(skip_validation_check=True).netting = netting
            if order.netting:
                order.payment_line_ids._align_netting_partner_bank()
        return super().draft2open()

    def cancel2draft(self):
        self.netting = False
        self.netting_move_ids.with_context(force_delete=True).unlink()
        return super().cancel2draft()

    def action_cancel(self):
        res = super().action_cancel()
        moves = self.netting_move_ids.filtered(lambda move: move.state != "cancel")
        draft_moves = moves.filtered(lambda move: move.state == "draft")
        draft_moves.with_context(force_delete=True).unlink()
        posted_moves = moves - draft_moves
        posted_moves.button_draft()
        posted_moves.button_cancel()
        return res

    def action_open_netting_moves(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "account.action_move_journal_line"
        )
        if self.netting_move_count == 1:
            action.update(
                {
                    "view_mode": "form,tree,kanban",
                    "views": False,
                    "view_id": False,
                    "res_id": self.netting_move_ids.id,
                }
            )
        else:
            action["domain"] = [("id", "in", self.netting_move_ids.ids)]
        action["context"] = dict(self.env.context, search_default_misc_filter=0)
        return action

    def _draft2open_payment_group_check(self, paydict):
        if not self.netting:
            return super()._draft2open_payment_group_check(paydict)
        net_sign = paydict["currency"].compare_amounts(paydict["total"], 0)
        if net_sign < 0:
            payline = paydict["paylines"][0]
            raise UserError(
                _(
                    "The net amount for partner '%(partner)s' and bank account "
                    "'%(bank_account)s' is negative (%(amount).2f). "
                    "Check the bank account of its negative lines.",
                    partner=payline.partner_id.name,
                    bank_account=payline.partner_bank_id.display_name or "-",
                    amount=paydict["total"],
                )
            )
        if net_sign == 0 and paydict["paylines"]._filter_negative():
            return
        return super()._draft2open_payment_group_check(paydict)

    def open2generated(self):
        self.ensure_one()
        if self.netting and not self.payment_ids:
            self.write(
                {
                    "state": "generated",
                    "date_generated": fields.Date.context_today(self),
                    "generated_user_id": self.env.uid,
                }
            )
            return {}
        return super().open2generated()

    def generated2uploaded(self):
        self.payment_line_ids._check_netting_line()
        res = super().generated2uploaded()
        for order in self.filtered("netting"):
            order._create_netting_moves()
        return res

    def _get_liquidity_accounts(self):
        self.ensure_one()
        journal = self.journal_id
        return (
            journal.default_account_id
            | journal.payment_debit_account_id
            | journal.payment_credit_account_id
        )

    def _create_netting_moves(self):
        self.ensure_one()
        group_lines = self.payment_mode_id.group_lines
        group_paylines = defaultdict(lambda: self.env["account.payment.line"])
        for payline in self.payment_line_ids - self.payment_ids.payment_line_ids:
            pay_key = payline.payment_line_hashcode() if group_lines else payline.id
            group_paylines[pay_key] |= payline
        moves = self.env["account.move"].create(
            [
                paylines._prepare_netting_move_vals()
                for paylines in group_paylines.values()
            ]
        )
        moves.action_post()
        paylines_by_move = dict(zip(moves, group_paylines.values()))
        for move, paylines in paylines_by_move.items():
            paylines._reconcile_netting_counterparts(move.line_ids)
        return paylines_by_move
