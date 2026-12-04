# -*- coding: utf-8 -*-
"""MO Tracking: recompute the new stored fields for existing Manufacturing Orders.

x_trk_pending_qty and x_trk_stage are stored fields and only recompute when a
tracked field (state, qc_state, qty_producing, qty_produced) changes, so they
start out empty/wrong for every MO that already existed before this version.
Recompute them once. Safe to run more than once. A problem here is logged and
never stops the module update; the figures correct themselves the next time
the MO's own tracked fields change.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

TRACKING_FIELDS = ('x_trk_pending_qty', 'x_trk_stage')


def migrate(cr, version):
    try:
        with cr.savepoint():
            env = api.Environment(cr, SUPERUSER_ID, {})
            productions = env['mrp.production'].with_context(active_test=False).search([])
            for name in TRACKING_FIELDS:
                env.add_to_compute(productions._fields[name], productions)
            env.flush_all()
            _logger.info('MO Tracking figures recomputed on %d manufacturing order(s)', len(productions))
    except Exception:  # noqa: BLE001
        _logger.exception('Could not recompute the MO Tracking figures of existing manufacturing orders')
