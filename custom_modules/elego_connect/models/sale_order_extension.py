# -*- coding: utf-8 -*-
"""Sales Order creation for dealer stock-replenishment POs — called by
Elego Connect API's OrdersService once Elego HQ approves a dealer PO
(docs/07-module-dealer-catalogue-po-payments.md §7.5 in the app's own
design repo). Auto-confirms on creation: per the 2026-09-01 decision
recorded in that repo's docs/20-project-status.md, the order lands in the
same Rajshri/Manohar approval queue as every other sale — the base
sale_order.py override (elegomotors_setup) arms that gate universally,
including for orders confirmed via the API, and this does not bypass or
extend it. Invoicing stays exactly as gated as it already is for retail
sales (named-accountant group + delivery-scan requirement).
"""
from datetime import datetime, time

import pytz

from odoo import api, fields, models

from .stock_lot_extension import is_delivery, utc_iso


class SaleOrderConnectExtension(models.Model):
    _inherit = 'sale.order'

    # 4th value alongside the 3 real salespeople (elegomotors_setup) so
    # dealer-originated orders are clearly distinguishable from retail
    # orders in every report/filter that groups by this field.
    x_actual_salesperson = fields.Selection(
        selection_add=[('elego_connect', 'Elego Connect (Dealer Orders)')],
        ondelete={'elego_connect': 'set default'},
    )

    # When Accounts / MD approval completed. The delivery estimator queues
    # approved orders by this (doc/delivery-estimate-api-plan.md §1); orders
    # approved before this field existed fall back to date_order there.
    x_approved_at = fields.Datetime(string='Approved On', copy=False, readonly=True)

    def _on_approval_recorded(self):
        result = super()._on_approval_recorded()
        for order in self:
            if (order.state == 'sale' and not order.pending_approval
                    and not order.x_approved_at):
                order.x_approved_at = fields.Datetime.now()
        return result

    @api.model
    def create_from_connect_po(self, vals):
        """vals: {poNumber, odooPartnerId, deliveryAddress, remarks,
        promisedDate (datetime.date or None),
        lines: [{odooProductId, quantity, unitPrice}]}. Returns
        (order, created) — idempotent on client_order_ref (= our
        poNumber): a retried call returns the existing order untouched
        rather than creating a duplicate, matching this app's idempotency
        convention (docs/02.5 in the app's design repo).

        promisedDate is the delivery date Connect quoted when it created
        the SO (doc/delivery-estimate-api-plan.md §4.4). It goes to the
        standard commitment_date, which Odoo also uses as the deadline
        on the delivery transfer."""
        existing = self.sudo().search([('client_order_ref', '=', vals['poNumber'])], limit=1)
        if existing:
            return existing, False

        note_parts = [f"Elego Connect PO {vals['poNumber']}"]
        if vals.get('deliveryAddress'):
            note_parts.append(f"Delivery address: {vals['deliveryAddress']}")
        if vals.get('remarks'):
            note_parts.append(f"Remarks: {vals['remarks']}")

        extra = {}
        if vals.get('promisedDate'):
            extra['commitment_date'] = self._connect_date_to_datetime(vals['promisedDate'])

        order = self.sudo().create({
            **extra,
            'partner_id': vals['odooPartnerId'],
            'client_order_ref': vals['poNumber'],
            'x_actual_salesperson': 'elego_connect',
            'note': '\n'.join(note_parts),
            'order_line': [
                (0, 0, {
                    'product_id': line['odooProductId'],
                    'product_uom_qty': line['quantity'],
                    'price_unit': line['unitPrice'],
                })
                for line in vals['lines']
            ],
        })
        order.action_confirm()
        return order, True

    @api.model
    def _connect_date_to_datetime(self, day):
        """A calendar date → naive-UTC datetime at 12:00 local time, so it
        shows as that same date for users in any Indian timezone (midnight
        local would display as the previous day in UTC-based views)."""
        tz = pytz.timezone(self.env.user.tz or self.env.company.partner_id.tz or 'Asia/Kolkata')
        return tz.localize(datetime.combine(day, time(12, 0))).astimezone(pytz.utc).replace(tzinfo=None)

    def connect_record_decision(self, decision, approver=None, reason=None, actor_label=None):
        """Accounts / MD approval, or a rejection, requested from the Elego
        Connect app. The existing approve/reject methods in elegomotors_setup
        only accept the real approver users; this runs them as sudo (same
        trusted-API approach as the warranty approve/reject) and notes the
        person who actually clicked in the app on the order's chatter, so
        Odoo's audit trail stays honest. Returns an error code or None."""
        self.ensure_one()
        order = self.sudo()
        if not order.pending_approval:
            return 'not_pending_approval'
        if decision == 'approve':
            if approver == 'accounts':
                order.action_approve_accounts()
            else:
                order.action_approve_manohar()
        else:
            order._do_reject(reason)
        if actor_label:
            order.message_post(
                body=f'(Requested via Elego Connect by {actor_label})',
                message_type='comment', subtype_xmlid='mail.mt_comment',
            )
        return None

    def _connect_status_moves(self):
        """The customer invoices and credit notes of this order: invoice_ids
        (moves linked through the order lines), plus any credit note that
        reverses one of them without being linked to the order lines (the
        Sales Return wizard in elegomotors_setup creates those), so the
        dealer's books see every credit note Elego issued on this order."""
        self.ensure_one()
        moves = self.invoice_ids
        if moves:
            moves |= self.env['account.move'].sudo().search([
                ('move_type', '=', 'out_refund'),
                ('reversed_entry_id', 'in', moves.ids),
                ('id', 'not in', moves.ids),
            ], order='id')
        return moves

    @api.model
    def _connect_line_gst_rate(self, line):
        """GST rate of an invoice line in percent: the sum of its percent
        taxes, with l10n_in group taxes flattened to their children (GST 18%
        = CGST 9% + SGST 9%, or IGST 18%). Cess is not GST and is left out.
        Same reading of the taxes as the Tax Invoice report
        (account.move._ego_gst_breakdown in elegomotors_setup)."""
        taxes = line.tax_ids
        if hasattr(taxes, 'flatten_taxes_hierarchy'):
            taxes = taxes.flatten_taxes_hierarchy()
        rate = sum(
            tax.amount for tax in taxes
            if tax.amount_type == 'percent' and 'CESS' not in (tax.name or '').upper()
        )
        return round(rate, 4)

    @api.model
    def _connect_invoice_lines_payload(self, move):
        """The product lines of an invoice / credit note, with the amounts
        Odoo stores on them (rounded to the currency). Section and note
        lines, and the tax / receivable journal items, are left out."""
        currency = move.currency_id
        lines = []
        for line in move.invoice_line_ids.filtered(lambda l: l.display_type == 'product'):
            price_subtotal = currency.round(line.price_subtotal)
            price_total = currency.round(line.price_total)
            lines.append({
                'odooProductId': line.product_id.id or None,
                'productName': line.product_id.display_name or line.name or None,
                'quantity': line.quantity,
                'priceUnit': line.price_unit,
                'discount': line.discount,
                'priceSubtotal': price_subtotal,
                'taxRate': self._connect_line_gst_rate(line),
                'taxAmount': currency.round(price_total - price_subtotal),
                'priceTotal': price_total,
            })
        return lines

    @api.model
    def _connect_invoice_payload(self, inv):
        currency = inv.currency_id
        return {
            'id': inv.id,
            # inv.name is False (not None) on an unnumbered draft/
            # cancelled invoice — Odoo's ORM convention for an
            # unset Char field. `or None` normalizes that to a real
            # JSON null instead of `false`, which broke the app's
            # JSON parsing (a String? field, not a bool).
            'number': inv.name or None,
            'state': inv.state,
            'paymentState': inv.payment_state,
            'amountTotal': inv.amount_total,
            'invoiceDate': inv.invoice_date.isoformat() if inv.invoice_date else None,
            # v18.0.1.4.0 (dealer books, one bill per posted invoice) - additive.
            # 'out_invoice' (tax invoice) or 'out_refund' (credit note).
            'moveType': inv.move_type,
            # The invoice a credit note reverses (reversed_entry_id); null for
            # an invoice, or for a credit note entered without one.
            'reversedMoveId': (inv.reversed_entry_id.id or None) if inv.move_type == 'out_refund' else None,
            # Positive for a credit note too, like amountTotal.
            'amountUntaxed': currency.round(inv.amount_untaxed),
            'amountTax': currency.round(inv.amount_tax),
            # Only for a posted move - a draft's lines can still change.
            'lines': self._connect_invoice_lines_payload(inv) if inv.state == 'posted' else None,
        }

    @api.model
    def _connect_delivered_serials(self, pickings):
        """The bikes (lots) these pickings delivered to the customer and that
        are still with a customer: for every done move line with a lot from a
        non-customer into a customer location, kept only when it is that
        lot's latest customer move - so a lot a return brought back (or that
        was delivered again on another order since) is left out, and a lot
        delivered, returned and delivered again here appears once.

        [{odooProductId, lotName, serial, pickingName, dateDone}] in delivery
        order. `serial` repeats lotName for Connect builds that read that
        name; dateDone is the picking's validation time, UTC with a Z."""
        lines = pickings.sudo().filtered(lambda p: p.state == 'done').move_line_ids.filtered(
            lambda l: l.lot_id and l.state == 'done' and is_delivery(l)
        )
        if not lines:
            return []
        last = lines.lot_id._connect_last_customer_moves()
        out = []
        for line in lines.sorted(lambda l: (l.picking_id.date_done or l.date, l.id)):
            if last.get(line.lot_id.id) != line:
                continue
            out.append({
                'odooProductId': line.product_id.id,
                'lotName': line.lot_id.name,
                'serial': line.lot_id.name,
                'pickingName': line.picking_id.name or None,
                'dateDone': utc_iso(line.picking_id.date_done or line.date),
            })
        return out

    def connect_status_payload(self):
        self.ensure_one()
        return {
            'odooSaleOrderId': self.id,
            'odooSaleOrderName': self.name,
            'state': self.state,
            'pendingApproval': self.pending_approval,
            'approvalAccounts': self.approval_accounts,
            'approvalManohar': self.approval_manohar,
            'rejectionReason': self.rejection_reason or None,
            'commitmentDate': (fields.Datetime.context_timestamp(self, self.commitment_date).date().isoformat()
                               if self.commitment_date else None),
            # sale.order invoice_status: 'invoiced' (every line invoiced up to
            # its ordered quantity), 'to invoice' (delivered/ordered quantity
            # waiting for an invoice), 'upselling', or 'no' (nothing to
            # invoice now — also a partly invoiced order waiting for its next
            # delivery, and a cancelled or unconfirmed order).
            'invoiceStatus': self.invoice_status or None,
            'invoices': [self._connect_invoice_payload(inv) for inv in self._connect_status_moves()],
            # v18.0.1.4.1 (additive): the VINs (lot names) that left on this
            # order's done deliveries to the customer and are still there, so
            # Connect credits the dealer's stock per VIN, not by quantity only.
            'deliveredSerials': self._connect_delivered_serials(self.picking_ids),
        }
