# -*- coding: utf-8 -*-
"""sale_mrp is now installed: recount the kit (battery-pack) Sales Order lines.

Until now sale_mrp was missing, so a kit SO line only counted moves of the kit
product itself, and a kit ships as its components (5 cells per pack): every
battery-pack line showed Delivered 0 however many packs had gone out. The
stored qty_delivered (and SO Tracking's Delivered / Return Qty) of existing
lines only recompute when one of their moves changes, so recount them once.

Only lines whose moves carry a kit BOM line are touched; every figure that
depends on them (to-invoice qty, invoice status, SO Tracking roll-ups) follows
through the ORM's own dependencies. Safe to run more than once. A problem here
is logged and never stops the module update.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    try:
        with cr.savepoint():
            env = api.Environment(cr, SUPERUSER_ID, {})
            Line = env['sale.order.line']
            lines = Line.search([
                ('move_ids.bom_line_id.bom_id.type', '=', 'phantom'),
                ('state', 'in', ('sale', 'cancel')),
            ])
            before = {line.id: line.qty_delivered for line in lines}
            # Same trigger a move change would fire: recompute qty_delivered
            # and everything that depends on it, for these lines only.
            lines.modified(['move_ids'])
            env.add_to_compute(Line._fields['qty_delivered'], lines)
            env.flush_all()
            changed = sum(1 for line in lines if line.qty_delivered != before[line.id])
            _logger.info(
                'sale_mrp: recounted %d kit Sales Order line(s), %d now show a different delivered qty',
                len(lines), changed)
    except Exception:  # noqa: BLE001
        _logger.exception('Could not recount delivered quantities of kit Sales Order lines')
