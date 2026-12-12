# -*- coding: utf-8 -*-
"""One-time correction of kit (battery pack) Sales Order lines shipped before
sale_mrp was installed, for EVERY pack that ships as its components.

Those lines kept Delivered 0 although their cells had gone out, so invoices
made then left the free pack off. Two things are corrected:

  1. Delivered is recounted from the cells actually shipped.
  2. A free pack left off an order whose priced lines are all invoiced is
     recorded as settled (x_ego_settled_qty): nothing is left to invoice for
     it and SO Tracking counts it as complete. Without this every such order
     would come back under "To Invoice" for a 0.00 line.

Priced lines are never settled. New deliveries never need any of this:
sale_mrp counts their packs as soon as the cells ship.
"""
from odoo import api, fields, models
from odoo.tools import float_compare, float_is_zero


class SaleOrderLineKitCatchUp(models.Model):
    _inherit = 'sale.order.line'

    x_ego_settled_qty = fields.Float(
        string='Settled Without Invoice', readonly=True, copy=False,
        digits='Product Unit of Measure',
        help='Free kit units shipped before Delivered was counted for kits, on '
             'an order already invoiced. Nothing is left to invoice for them.',
    )

    @api.depends('x_ego_settled_qty')
    def _compute_qty_to_invoice(self):
        super()._compute_qty_to_invoice()
        for line in self:
            if line.x_ego_settled_qty and line.qty_to_invoice > 0:
                line.qty_to_invoice = max(line.qty_to_invoice - line.x_ego_settled_qty, 0.0)

    @api.depends('x_ego_settled_qty')
    def _compute_invoice_status(self):
        super()._compute_invoice_status()
        for line in self:
            if not line.x_ego_settled_qty or line.state != 'sale':
                continue
            rounding = line.product_uom.rounding or 0.01
            if (float_is_zero(line.qty_to_invoice, precision_rounding=rounding)
                    and float_compare(line.qty_invoiced + line.x_ego_settled_qty,
                                      line.product_uom_qty, precision_rounding=rounding) >= 0):
                line.invoice_status = 'invoiced'

    @api.model
    def _ego_catch_up_kit_lines(self):
        """Recount every shipped kit line, then settle the free ones that the
        missing count had kept off an already invoiced order. Safe to run more
        than once. Returns (lines whose Delivered changed, lines settled)."""
        lines = self.search([
            ('move_ids.bom_line_id.bom_id.type', '=', 'phantom'),
            ('state', 'in', ('sale', 'cancel')),
        ])
        before = {line.id: line.qty_delivered for line in lines}
        lines.modified(['move_ids'])
        self.env.add_to_compute(self._fields['qty_delivered'], lines)
        self.env.flush_all()
        changed = lines.filtered(lambda l: l.qty_delivered != before[l.id])
        # Only lines this very recount lifted: a line that was already right is
        # an ordinary line and stays waiting for its invoice.
        settled = changed.filtered(
            lambda l: l.qty_delivered > before[l.id] and l._ego_is_settleable())
        for line in settled:
            line.x_ego_settled_qty = line.product_uom_qty - line.qty_invoiced
        self.env.flush_all()
        return changed, settled

    def _ego_is_settleable(self):
        self.ensure_one()
        order = self.order_id
        rounding = self.product_uom.rounding or 0.01

        def short(qty, wanted):
            return float_compare(qty, wanted, precision_rounding=rounding) < 0

        if order.state != 'sale' or not float_is_zero(self.price_unit, precision_digits=2):
            return False
        # Everything ordered has shipped, and the invoice did not carry it all.
        if short(self.qty_delivered, self.product_uom_qty) or not short(self.qty_invoiced, self.product_uom_qty):
            return False
        if self.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
            return False
        if not order.invoice_ids.filtered(
                lambda m: m.move_type == 'out_invoice' and m.state == 'posted'):
            return False
        # Every priced line is fully invoiced: no later invoice would carry
        # this free line anyway.
        return not order.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment
            and not float_is_zero(l.price_unit, precision_digits=2)
            and float_compare(l.qty_invoiced, l.product_uom_qty,
                              precision_rounding=l.product_uom.rounding or 0.01) < 0)
