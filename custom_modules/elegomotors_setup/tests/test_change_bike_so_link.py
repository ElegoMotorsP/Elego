# -*- coding: utf-8 -*-
"""Change Bike (Modify Delivery > Change Colour) keeps the Sales Order link.

Before the fix:
  - single-bike combo line: the wizard swapped the delivery move's product
    first, and Odoo's sale_stock StockMove.write() then cleared the move's
    sale_line_id (product no longer matched the line). The SO line sync ran
    after and found no line: the SO kept the old colour, a pricing-review
    note was posted, and the bike's battery/charger were not completed on
    validation (backorder prompt, bike not counted as delivered).
  - multi-bike combo line: the new-colour unit's share of cells/charger was
    put on moves with no SO line at all, so they never counted as delivered
    and were never completed with that bike.

Runs as Amit (Store), like TestBikeDeliveryInvoiceGate.

    odoo-bin -d <db> -u elegomotors_setup --test-enable --test-tags /elegomotors_setup:TestChangeBikeSoLink --stop-after-init
"""
from odoo import Command
from odoo.tests.common import TransactionCase, tagged

PRICE = 49047.62


@tagged('post_install', '-at_install')
class TestChangeBikeSoLink(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.amit = env.ref('elegomotors_setup.user_ego_amit', raise_if_not_found=False)
        cls.fg = env.ref('elegomotors_setup.location_ego_fg', raise_if_not_found=False)
        change_group = env.ref('elegomotors_setup.group_delivery_change_operator', raise_if_not_found=False)
        if cls.amit and change_group:
            change_group.users = [Command.link(cls.amit.id)]

        colour = env['product.attribute'].create({
            'name': 'ZZ CB Colour', 'create_variant': 'always',
            'value_ids': [Command.create({'name': 'Red'}), Command.create({'name': 'Black'})],
        })
        tmpl = env['product.template'].create({
            'name': 'ZZ CB Test Bike', 'type': 'consu', 'is_storable': True,
            'tracking': 'serial', 'x_is_ego_bike': True, 'x_serial_prefix': 'ZZCB',
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': PRICE,
            'attribute_line_ids': [Command.create({
                'attribute_id': colour.id, 'value_ids': [Command.set(colour.value_ids.ids)],
            })],
        })
        variants = tmpl.product_variant_ids
        cls.red = variants.filtered(lambda v: 'Red' in v.display_name)
        cls.black = variants.filtered(lambda v: 'Black' in v.display_name)

        cls.cell = env['product.product'].create({
            'name': 'ZZ CB Cell 12V', 'type': 'consu', 'is_storable': True,
        })
        cls.pack = env['product.product'].create({
            'name': 'ZZ CB Pack 60V32Ah', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 0.0,
        })
        env['mrp.bom'].create({
            'product_tmpl_id': cls.pack.product_tmpl_id.id, 'product_qty': 1.0, 'type': 'phantom',
            'bom_line_ids': [Command.create({'product_id': cls.cell.id, 'product_qty': 5.0})],
        })
        cls.charger = env['product.product'].create({
            'name': 'ZZ CB Charger 60V', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'order', 'list_price': 0.0,
        })
        cls.lots = {}
        for variant, tag in ((cls.red, 'R'), (cls.black, 'B')):
            cls.lots[variant] = env['stock.lot'].create([
                {'name': f'ZZCB-{tag}-{n}', 'product_id': variant.id} for n in (1, 2, 3)
            ])
            if cls.fg:
                for lot in cls.lots[variant]:
                    env['stock.quant']._update_available_quantity(variant, cls.fg, 1, lot_id=lot)
        cls.dealer = env['res.partner'].create({'name': 'ZZ CB Test Dealer'})

    def setUp(self):
        super().setUp()
        if not (self.amit and self.fg):
            self.skipTest('ElegoMotors users/locations not loaded')
        if 'qty_done' not in self.env['stock.move.line']._fields:
            self.skipTest('needs stock_barcode (qty_done on move lines)')

    # -- helpers ----------------------------------------------------------

    def _order(self, combos):
        """combos: list of (bike variant, qty) — each a combo-added bike line
        followed by its 0-priced pack and charger lines."""
        lines, seq = [], 10
        for bike, qty in combos:
            lines += [
                Command.create({'product_id': bike.id, 'product_uom_qty': qty,
                                'price_unit': PRICE, 'sequence': seq}),
                Command.create({'product_id': self.pack.id, 'product_uom_qty': qty, 'price_unit': 0.0,
                                'x_is_combo_item': True, 'sequence': seq + 1}),
                Command.create({'product_id': self.charger.id, 'product_uom_qty': qty, 'price_unit': 0.0,
                                'x_is_combo_item': True, 'sequence': seq + 2}),
            ]
            seq += 10
        order = self.env['sale.order'].create({
            'partner_id': self.dealer.id, 'x_actual_salesperson': 'priyanka_sutar',
            'order_line': lines,
        })
        order.action_confirm()
        if order.pending_approval:
            order.action_approve_accounts()
        delivery = order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        self.assertEqual(len(delivery), 1)
        group = delivery.picking_type_id.group_id
        if group:
            group.users = [Command.link(self.amit.id)]
        for product in (self.cell, self.charger):
            self.env['stock.quant']._update_available_quantity(product, delivery.location_id, 100)
        return order, delivery

    def _scan(self, picking, lot):
        result = picking.with_user(self.amit)._scan_bike_unit(lot.name)
        self.assertTrue(result['success'], result['message'])

    def _change_colour(self, picking, from_variant, to_variant, scanned=False):
        wiz = self.env['elegomotors.delivery.change.wizard'].with_user(self.amit).create(
            {'picking_id': picking.id})
        line = wiz.line_ids.filtered(
            lambda l: l.move_id.product_id == from_variant and bool(l.lot_id) == scanned)[:1]
        self.assertTrue(line)
        line.write({'action': 'change_bike', 'new_product_id': to_variant.id})
        wiz.reason = 'customer asked for another colour'
        wiz.with_user(self.amit).action_apply()

    def _validate(self, picking, backorder=True):
        res = picking.with_user(self.amit).button_validate()
        prompted = isinstance(res, dict) and res.get('res_model') == 'stock.backorder.confirmation'
        if prompted:
            wizard = self.env['stock.backorder.confirmation'].with_user(self.amit).with_context(
                **res['context']).create({})
            wizard.process() if backorder else wizard.process_cancel_backorder()
        self.assertEqual(picking.state, 'done')
        return prompted

    def _line(self, order, product):
        return order.order_line.filtered(lambda l: l.product_id == product)

    def _review_notes(self, order):
        # Posted on the Sales Order, or on the delivery when the bike move
        # has already lost its SO link (unchanged behaviour).
        messages = order.message_ids | order.picking_ids.message_ids
        return messages.filtered(lambda m: 'pricing review needed' in (m.body or ''))

    # -- single-bike combo line: colour swapped in place ------------------

    def test_unlocked_order_scanned_then_changed_keeps_so_link(self):
        order, delivery = self._order([(self.red, 1)])
        order.action_unlock()
        bike_line = self._line(order, self.red)
        tax_before = bike_line.tax_id
        self._scan(delivery, self.lots[self.red][0])
        self._change_colour(delivery, self.red, self.black, scanned=True)

        bike_move = delivery.move_ids.filtered(lambda m: m.product_id == self.black)
        self.assertEqual(bike_move.sale_line_id, bike_line, 'move still linked to its SO line')
        self.assertEqual(bike_line.product_id, self.black, 'SO line follows the new colour')
        self.assertAlmostEqual(bike_line.price_unit, PRICE, places=2, msg='combo price kept')
        self.assertEqual(bike_line.tax_id, tax_before)
        self.assertFalse(self._review_notes(order), 'no manual review needed')
        self.assertEqual(len(order.order_line), 3, 'no SO line added')
        self.assertEqual(len(delivery.move_ids.filtered(lambda m: m.state != 'cancel')), 3,
                         'no duplicate move: bike, cells, charger')

        self._scan(delivery, self.lots[self.black][0])
        prompted = self._validate(delivery)
        self.assertFalse(prompted, 'battery and charger ship with the bike: no backorder')
        self.assertAlmostEqual(bike_line.qty_delivered, 1)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 1)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 1)
        self.assertEqual(
            delivery.move_line_ids.filtered(lambda ml: ml.product_id == self.black).lot_id,
            self.lots[self.black][0])

        invoice = order._create_invoices()
        bike_inv = invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.black)
        self.assertAlmostEqual(bike_inv.quantity, 1)
        self.assertAlmostEqual(bike_inv.price_unit, PRICE, places=2)
        self.assertFalse(invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.red))

    def test_locked_order_is_left_alone_but_accessories_still_ship(self):
        """Lock Confirmed Sales: Odoo refuses any product change on the SO
        line, so it is never forced. The SO keeps the old colour and is
        flagged for Accounts (as before); the battery and charger now still
        ship with the bike and count as delivered."""
        order, delivery = self._order([(self.red, 1)])
        order.action_lock()
        bike_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self.assertEqual(bike_line.product_id, self.red, 'locked SO line untouched')
        self.assertAlmostEqual(bike_line.price_unit, PRICE, places=2)
        self.assertTrue(self._review_notes(order), 'Accounts asked to review')

        self._scan(delivery, self.lots[self.black][1])
        self.assertFalse(self._validate(delivery), 'no backorder for battery/charger')
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 1)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 1)

    # -- multi-bike combo line: one unit split off ------------------------

    def _split_order(self):
        order, delivery = self._order([(self.red, 2)])
        self._change_colour(delivery, self.red, self.black, scanned=False)
        red_move = delivery.move_ids.filtered(lambda m: m.product_id == self.red)
        black_move = delivery.move_ids.filtered(lambda m: m.product_id == self.black)
        return order, delivery, red_move, black_move

    def test_multi_bike_split_accessories_stay_on_their_so_lines(self):
        order, delivery, red_move, black_move = self._split_order()
        pack_line, charger_line = self._line(order, self.pack), self._line(order, self.charger)
        self.assertEqual(red_move.product_uom_qty, 1)
        self.assertEqual(black_move.product_uom_qty, 1)

        black_acc = delivery._combo_accessory_moves(black_move)
        red_acc = delivery._combo_accessory_moves(red_move)
        self.assertFalse(black_acc & red_acc)
        for acc, label in ((black_acc, 'black'), (red_acc, 'red')):
            cells = acc.filtered(lambda m: m.product_id == self.cell)
            charger = acc.filtered(lambda m: m.product_id == self.charger)
            self.assertAlmostEqual(cells.product_uom_qty, 5, msg=label)
            self.assertAlmostEqual(charger.product_uom_qty, 1, msg=label)
            self.assertEqual(cells.sale_line_id, pack_line, label)
            self.assertTrue(cells.bom_line_id, label)
            self.assertEqual(charger.sale_line_id, charger_line, label)
        self.assertEqual(black_acc.x_combo_bike_move_id, black_move)

        self._scan(delivery, self.lots[self.red][0])
        self._scan(delivery, self.lots[self.black][0])
        self.assertFalse(self._validate(delivery), 'every accessory shipped with its bike')
        self.assertAlmostEqual(pack_line.qty_delivered, 2)
        self.assertAlmostEqual(charger_line.qty_delivered, 2)
        # The SO line is not split on a confirmed order (that would re-run
        # Odoo procurement): the new-colour unit stays outside it and
        # Accounts is asked to review, as before.
        self.assertAlmostEqual(self._line(order, self.red).qty_delivered, 1)
        self.assertTrue(self._review_notes(order))

    def test_multi_bike_split_partial_ships_only_the_scanned_bikes_accessories(self):
        order, delivery, red_move, black_move = self._split_order()
        self._scan(delivery, self.lots[self.black][0])
        self.assertTrue(self._validate(delivery, backorder=True))
        shipped = delivery.move_ids.filtered(lambda m: m.state == 'done')
        self.assertAlmostEqual(sum(shipped.filtered(lambda m: m.product_id == self.cell).mapped('quantity')), 5)
        self.assertAlmostEqual(sum(shipped.filtered(lambda m: m.product_id == self.charger).mapped('quantity')), 1)
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 1)

        backorder = order.picking_ids.filtered(lambda p: p.backorder_id == delivery)
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.filtered(lambda m: m.product_id == self.red).product_uom_qty, 1)
        self._scan(backorder, self.lots[self.red][1])
        self.assertFalse(self._validate(backorder))
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 2)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 2)

    def test_split_never_tops_up_another_lines_move(self):
        order, delivery = self._order([(self.red, 2), (self.black, 1)])
        black_line = self._line(order, self.black)
        black_line_move = delivery.move_ids.filtered(lambda m: m.sale_line_id == black_line)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self.assertEqual(black_line_move.product_uom_qty, 1, "the Black line's own move is untouched")
        black_moves = delivery.move_ids.filtered(lambda m: m.product_id == self.black)
        self.assertEqual(len(black_moves), 2)
        self.assertAlmostEqual(sum(delivery._combo_accessory_moves(black_line_move).filtered(
            lambda m: m.product_id == self.cell).mapped('product_uom_qty')), 5)
