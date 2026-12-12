# -*- coding: utf-8 -*-
"""Correct the kit (battery pack) Sales Order lines shipped before sale_mrp
was installed. See models/kit_catch_up.py. Moves no stock and touches no
invoice. A problem here is logged and never stops the module update."""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    try:
        with cr.savepoint():
            env = api.Environment(cr, SUPERUSER_ID, {})
            changed, settled = env['sale.order.line']._ego_catch_up_kit_lines()
            _logger.info(
                'Kit catch-up: %d line(s) on %d order(s) recounted; %d free line(s) on '
                '%d order(s) settled. Line ids recounted: %s. Settled: %s',
                len(changed), len(changed.order_id), len(settled), len(settled.order_id),
                changed.ids, settled.ids)
    except Exception:  # noqa: BLE001
        _logger.exception('Kit catch-up failed; nothing was changed')
