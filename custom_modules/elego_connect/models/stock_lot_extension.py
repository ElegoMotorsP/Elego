# -*- coding: utf-8 -*-
"""Where a bike (stock.lot) went to: the dealer Elego delivered it to, for
Elego Connect (v18.0.1.4.1).

Connect credits a dealer's stock per VIN from the Sales Order status payload
(deliveredSerials) and, before a dealer sells a VIN it has no VIN record of,
asks /elegomotors/warranty/resolve-chassis who that bike was delivered to
(deliveredTo), so a bike still in Elego's store or delivered to another
dealer cannot be sold - and warranty-registered - by the wrong dealer.

A lot's "customer moves" are its done move lines into or out of a customer
location: a delivery (into) or a customer return (out of). The latest one
says where the bike is: delivered to that picking's partner, or back with
Elego after a return.
"""
from odoo import models


def utc_iso(value):
    """A naive-UTC Odoo Datetime as ISO 8601 with a Z, or None."""
    return value.isoformat() + 'Z' if value else None


def is_delivery(move_line):
    return move_line.location_dest_id.usage == 'customer' and move_line.location_id.usage != 'customer'


class StockLotConnectExtension(models.Model):
    _inherit = 'stock.lot'

    def _connect_last_customer_moves(self):
        """{lot id: its latest done move line into / out of a customer location}."""
        if not self:
            return {}
        lines = self.env['stock.move.line'].sudo().search([
            ('lot_id', 'in', self.ids),
            ('state', '=', 'done'),
            '|', ('location_dest_id.usage', '=', 'customer'), ('location_id.usage', '=', 'customer'),
        ], order='date desc, id desc')
        last = {}
        for line in lines:
            last.setdefault(line.lot_id.id, line)
        return last

    def connect_delivered_to(self):
        """The dealer this bike was last delivered to, or None when it is not
        with a customer (never delivered, or brought back by a return):
        {partnerId, dealerCode, pickingName, dateDone}. partnerId is the
        commercial partner (the dealer company, not its delivery address)."""
        self.ensure_one()
        line = self._connect_last_customer_moves().get(self.id)
        if not line or not is_delivery(line):
            return None
        partner = line.picking_id.partner_id or line.move_id.partner_id
        commercial = partner.commercial_partner_id
        return {
            'partnerId': commercial.id or None,
            'dealerCode': partner.x_dealer_code or commercial.x_dealer_code or None,
            'pickingName': line.picking_id.name or None,
            'dateDone': utc_iso(line.picking_id.date_done or line.date),
        }
