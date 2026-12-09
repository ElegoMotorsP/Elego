# -*- coding: utf-8 -*-
"""Keep the agreed price of existing combo lines when their quantity is edited.

Lines added by "Add Bike Combo" before 18.0.177 stored their agreed price as
if Odoo had computed it, so editing the quantity of an open, uninvoiced line
reset the bike to its list price (and a ₹0 pack/charger to its own price).
This marks those agreed prices as set by hand (technical_price_unit only).
Prices, quantities, taxes and invoices are not changed.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    fixed = env['sale.order.line']._ego_protect_agreed_prices()
    _logger.info('Combo agreed prices protected on %s open sale order lines: %s',
                 len(fixed), fixed)
