# -*- coding: utf-8 -*-
"""A scanned bike ships its own battery and charger, also when only some of
the bikes on its line are scanned.

Before: a line of two bikes with ONE scanned shipped the bike alone and left
every cell and charger of the line in the backorder (EGO-SO-00493, 00495), so
the Sales Order read the pack and charger as Delivered 0.

Runs as Amit (Store), like TestChangeBikeSoLink.

    odoo-bin -d <db> -u elegomotors_setup --test-enable --test-tags /elegomotors_setup:TestPartialScanAccessories --stop-after-init
"""
from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPartialScanAccessories(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.amit = env.ref('elegomotors_setup.user_ego_amit', raise_if_not_found=False)
        cls.fg = env.ref('elegomotors_setup.location_ego_fg', raise_if_not_found=False)
        tmpl = env['product.template'].create({
            'name': 'ZZ PS Test Bike', 'type': 'consu', 'is_storable': True,
            'tracking': 'serial', 'x_is_ego_bike': True, 'x_serial_prefix': 'ZZPS',
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 40000.0,
        })
        cls.bike = tmpl.product_variant_id
        cls.cell = env['product.product'].create({
            'name': 'ZZ PS Cell 12V', 'type': 'consu', 'is_storable': True})
        cls.pack = env['product.product'].create({
            'name': 'ZZ PS Pack 60V32Ah', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 0.0})
        env['mrp.bom'].create({
            'product_tmpl_id': cls.pack.product_tmpl_id.id, 'product_qty': 1.0, 'type': 'phantom',
            'bom_line_ids': [Command.create({'product_id': cls.cell.id, 'product_qty': 5.0})]})
        cls.charger = env['product.product'].create({
            'name': 'ZZ PS Charger 60V', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 0.0})
        cls.lots = env['stock.lot'].create([
            {'name': 'ZZPS-%d' % n, 'product_id': cls.bike.id} for n in (1, 2, 3, 4)])
        if cls.fg:
            for lot in cls.lots:
                env['stock.quant']._update_available_quantity(cls.bike, cls.fg, 1, lot_id=lot)
        cls.dealer = env['res.partner'].create({'name': 'ZZ PS Test Dealer'})

    def setUp(self):
        super().setUp()
        if not (self.amit and self.fg):
            self.skipTest('ElegoMotors users/locations not loaded')
        if 'qty_done' not in self.env['stock.move.line']._fields:
            self.skipTest('needs stock_barcode (qty_done on move lines)')

    # -- helpers ----------------------------------------------------------

    def _order(self, bikes):
        """One combo line of `bikes` bikes, with its pack and charger."""
        order = self.env['sale.order'].create({
            'partner_id': self.dealer.id, 'x_actual_salesperson': 'priyanka_sutar',
            'order_line': [
                Command.create({'product_id': self.bike.id, 'product_uom_qty': bikes,
                                'price_unit': 40000.0, 'sequence': 10}),
                Command.create({'product_id': self.pack.id, 'product_uom_qty': bikes, 'price_unit': 0.0,
                                'x_is_combo_item': True, 'sequence': 11}),
                Command.create({'product_id': self.charger.id, 'product_uom_qty': bikes, 'price_unit': 0.0,
                                'x_is_combo_item': True, 'sequence': 12}),
            ]})
        order.action_confirm()
        if order.pending_approval:
            order.action_approve_accounts()
        delivery = order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        group = delivery.picking_type_id.group_id
        if group:
            group.users = [Command.link(self.amit.id)]
        for product in (self.cell, self.charger):
            self.env['stock.quant']._update_available_quantity(product, delivery.location_id, 100)
        return order, delivery

    def _scan(self, picking, lot):
        result = picking.with_user(self.amit)._scan_bike_unit(lot.name)
        self.assertTrue(result['success'], result['message'])

    def _validate(self, picking):
        res = picking.with_user(self.amit).button_validate()
        if isinstance(res, dict) and res.get('res_model') == 'stock.backorder.confirmation':
            self.env['stock.backorder.confirmation'].with_user(self.amit).with_context(
                **res['context']).create({}).process()
        self.assertEqual(picking.state, 'done')

    def _line(self, order, product):
        return order.order_line.filtered(lambda l: l.product_id == product)

    def _done_qty(self, picking, product):
        return sum(picking.move_ids.filtered(
            lambda m: m.product_id == product and m.state == 'done').mapped('quantity'))

    def _open_qty(self, order, product):
        moves = order.picking_ids.move_ids.filtered(
            lambda m: m.product_id == product and m.state not in ('done', 'cancel'))
        return sum(moves.mapped('product_uom_qty'))

    # -- going forward ----------------------------------------------------

    def test_one_bike_of_two_ships_its_own_battery_and_charger(self):
        order, delivery = self._order(2)
        self._scan(delivery, self.lots[0])
        self._validate(delivery)
        self.assertAlmostEqual(self._done_qty(delivery, self.bike), 1.0)
        self.assertAlmostEqual(self._done_qty(delivery, self.cell), 5.0)
        self.assertAlmostEqual(self._done_qty(delivery, self.charger), 1.0)
        self.assertAlmostEqual(self._line(order, self.bike).qty_delivered, 1.0)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 1.0)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 1.0)
        # what is left waits with the unscanned bike
        self.assertAlmostEqual(self._open_qty(order, self.bike), 1.0)
        self.assertAlmostEqual(self._open_qty(order, self.cell), 5.0)
        self.assertAlmostEqual(self._open_qty(order, self.charger), 1.0)

    def test_every_bike_scanned_ships_everything_as_before(self):
        order, delivery = self._order(2)
        self._scan(delivery, self.lots[0])
        self._scan(delivery, self.lots[1])
        self._validate(delivery)
        self.assertAlmostEqual(self._done_qty(delivery, self.cell), 10.0)
        self.assertAlmostEqual(self._done_qty(delivery, self.charger), 2.0)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 2.0)
        self.assertFalse(self._open_qty(order, self.cell))

    def test_second_delivery_completes_the_rest(self):
        order, delivery = self._order(2)
        self._scan(delivery, self.lots[0])
        self._validate(delivery)
        backorder = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
        self._scan(backorder, self.lots[1])
        self._validate(backorder)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 2.0)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 2.0)

    # -- repair of orders already stuck -----------------------------------

    def _stuck_order(self):
        """The old outcome: one bike shipped, every cell and charger left in
        the backorder. Built by shipping only the bike move."""
        order, delivery = self._order(2)
        self._scan(delivery, self.lots[0])
        for move in delivery.move_ids:
            if move.product_id == self.bike:
                # Odoo reserved a serial for BOTH bikes; ship only the scanned one.
                scanned = move.move_line_ids.filtered(lambda ml: ml.qty_done > 0)
                (move.move_line_ids - scanned).unlink()
            else:
                move.quantity = 0.0
            move.picked = True
        delivery._action_done()
        self.assertAlmostEqual(self._line(order, self.bike).qty_delivered, 1.0, msg='one bike shipped, not both')
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 0.0)
        self.assertAlmostEqual(self._open_qty(order, self.cell), 10.0)
        return order

    def test_repair_preview_changes_nothing(self):
        order = self._stuck_order()
        rows = self.env['stock.picking']._ego_ship_accessories_of_shipped_bikes()
        mine = [r for r in rows if r['order'] == order.name]
        self.assertEqual(sorted(r['qty'] for r in mine), [1.0, 5.0])
        self.assertAlmostEqual(self._open_qty(order, self.cell), 10.0)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 0.0)

    def test_repair_ships_only_the_cells_of_the_bikes_already_shipped(self):
        order = self._stuck_order()
        pickings_before = order.picking_ids
        open_before = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
        self.env['stock.picking']._ego_ship_accessories_of_shipped_bikes(apply=True)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 1.0)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 1.0)
        self.assertAlmostEqual(self._open_qty(order, self.cell), 5.0, msg='the unshipped bike keeps its 5')
        self.assertAlmostEqual(self._open_qty(order, self.charger), 1.0)
        self.assertAlmostEqual(self._open_qty(order, self.bike), 1.0)
        # the same delivery stays open under its own number: nothing validated,
        # no new delivery, so no second "shipped" message to the customer
        self.assertEqual(order.picking_ids, pickings_before, 'no new delivery')
        self.assertEqual(
            order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')), open_before)
        self.assertNotEqual(open_before.state, 'done')
        # a second run finds nothing more to do for this order
        rows = self.env['stock.picking']._ego_ship_accessories_of_shipped_bikes()
        self.assertFalse([r for r in rows if r['order'] == order.name])
