# -*- coding: utf-8 -*-
"""Repair of deliveries where a bike shipped without its battery/charger.

Before the proportional rule in StockPicking._ego_complete_combo_accessories,
scanning ONE bike of a two-bike line shipped the bike alone and left ALL the
line's cells and chargers in the backorder (EGO-SO-00493, 00495, ...). Those
accessories physically went with the bikes, so the backorder still lists them
as to-ship and the Sales Order shows the pack and charger as Delivered 0.

Run from the Odoo shell, preview first (nothing is saved):

    env['stock.picking']._ego_ship_accessories_of_shipped_bikes()

then, once the list is right:

    env['stock.picking']._ego_ship_accessories_of_shipped_bikes(apply=True)
    env.cr.commit()

Only combo accessories of bikes that have ALREADY shipped are touched, in the
same share as the bikes (cells for the bikes delivered, not for the rest).
Orders touched by Change Bike are listed but never changed. Stock moves as in
an ordinary validation of those moves; the deliveries are not validated (no
"shipped" message is sent to the customer) and no invoice is created or altered.
"""
import math

from odoo import api, models
from odoo.tools import float_compare


class SaleOrderLineComboParent(models.Model):
    _inherit = 'sale.order.line'

    def _ego_combo_parent_line(self):
        """The bike line this combo accessory line belongs to: the nearest
        preceding bike line of its order (how Add Bike Combo creates them)."""
        self.ensure_one()
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        parent = self.env['sale.order.line']
        for line in self.order_id.order_line.sorted('sequence'):
            if line.id == self.id:
                return parent
            if line.display_type:
                continue
            if line.product_id.product_tmpl_id in bike_tmpls:
                parent = line
        return self.env['sale.order.line']


class StockPickingAccessoryRepair(models.Model):
    _inherit = 'stock.picking'

    @api.model
    def _ego_ship_accessories_of_shipped_bikes(self, apply=False):
        """Complete the open battery/charger moves of bikes already delivered.
        Returns the rows it found; with apply=True also ships them and settles
        the free lines the same way the one-time kit catch-up does."""
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        pickings = self.search([
            ('picking_type_code', '=', 'outgoing'),
            ('state', 'in', ('confirmed', 'waiting', 'assigned')),
        ])
        rows, skipped = [], []
        for picking in pickings:
            for move in picking.move_ids.filtered(
                lambda m: m.state not in ('done', 'cancel') and m.sale_line_id
                and m.sale_line_id.x_is_combo_item and m.product_id.tracking == 'none'
                and m.product_id.product_tmpl_id not in bike_tmpls
            ):
                line = move.sale_line_id
                order = line.order_id
                parent = line._ego_combo_parent_line()
                if not parent or parent.product_uom_qty <= 0 or not parent.qty_delivered:
                    continue
                if order.order_line.filtered(lambda l: l.x_replaces_line_id or l.x_change_bike_moved_qty):
                    skipped.append((order.name, picking.name, move.product_id.display_name, 'Change Bike order'))
                    continue
                share = min(parent.qty_delivered / parent.product_uom_qty, 1.0)
                same = line.move_ids.filtered(lambda m: m.state != 'cancel' and m.product_id == move.product_id)
                total = sum(same.mapped('product_uom_qty'))
                shipped = sum(m.quantity for m in same if m.state == 'done'
                              and m.location_dest_id.usage == 'customer')
                to_ship = min(math.floor(total * share + 1e-6) - shipped, move.product_uom_qty)
                if float_compare(to_ship, 0.0, precision_digits=3) <= 0:
                    continue
                rows.append({
                    'picking': picking, 'move': move, 'line': line, 'qty': to_ship,
                    'order': order.name, 'product': move.product_id.display_name,
                    'bikes': '%g of %g' % (parent.qty_delivered, parent.product_uom_qty),
                })

        print('=== %s === accessory lines to ship: %d, on %d order(s), %d picking(s)' % (
            'APPLY' if apply else 'PREVIEW (nothing saved)', len(rows),
            len({r['order'] for r in rows}), len({r['picking'].id for r in rows})))
        for r in sorted(rows, key=lambda r: (r['order'], r['picking'].name)):
            print('  %s | %s | %s | ship %g | bikes delivered %s' % (
                r['order'], r['picking'].name, r['product'], r['qty'], r['bikes']))
        for order, picking, product, why in skipped:
            print('  LEFT ALONE: %s | %s | %s | %s' % (order, picking, product, why))
        if not apply:
            return rows

        # Only these moves are completed. The unshipped part of a move is split
        # off first and stays in the SAME delivery, and the completion runs with
        # cancel_backorder so Odoo neither cancels that part nor opens a new
        # delivery: the delivery's other moves are untouched, it stays open
        # under its own number, and no "your order has been shipped" message
        # goes to the customer again.
        lines = self.env['sale.order.line']
        moves = self.env['stock.move']
        for r in rows:
            move = r['move']
            rest = move.product_uom_qty - r['qty']
            if float_compare(rest, 0.0, precision_digits=3) > 0:
                vals = move._split(move.product_uom._compute_quantity(rest, move.product_id.uom_id))
                self.env['stock.move'].create(vals).with_context(
                    bypass_entire_pack=True, bypass_procurement_creation=True,
                )._action_confirm(merge=False)
            move.quantity = r['qty']
            move.picked = True
            moves |= move
            lines |= r['line']
        moves._action_done(cancel_backorder=True)
        self.env.flush_all()
        settled = lines.filtered(lambda l: l._ego_is_settleable())
        for line in settled:
            line.x_ego_settled_qty = line.product_uom_qty - line.qty_invoiced
        self.env.flush_all()
        print('=== shipped %d line(s); %d free line(s) settled (nothing left to invoice) ===' % (
            len(rows), len(settled)))
        return rows
