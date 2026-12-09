# -*- coding: utf-8 -*-
"""Change Bike (Modify Delivery > Change Colour): the bike's battery/charger
stay on their Sales Order lines and ship with the bike.

Odoo (sale_stock) never lets an SO line's product change once the line has
a delivery move, and unlinks a delivery move whose product no longer
matches its line. So the changed bike itself cannot stay on its SO line;
it is flagged for Accounts (pricing review note), as before.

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
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

PRICE = 49047.62
OTHER_PRICE = 30000.00
AGREED = 41000.00  # a combo price below the bike's list price (PRICE)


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
        cls.gst = env['account.tax'].create({
            'name': 'ZZ CB GST 5%', 'amount': 5.0, 'amount_type': 'percent', 'type_tax_use': 'sale',
        })
        tmpl.taxes_id = [Command.set(cls.gst.ids)]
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
        """combos: list of (bike variant, qty[, price[, discount]]) — each a
        combo-added bike line followed by its 0-priced pack and charger lines."""
        lines, seq = [], 10
        for bike, qty, *rest in combos:
            price = rest[0] if rest else PRICE
            discount = rest[1] if len(rest) > 1 else 0.0
            lines += [
                Command.create({'product_id': bike.id, 'product_uom_qty': qty,
                                'price_unit': price, 'discount': discount, 'sequence': seq,
                                'tax_id': [Command.set(self.gst.ids)]}),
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

    def _invoice(self, order):
        invoice = order._create_invoices()
        invoice.action_post()
        return invoice

    def _bike_invoice_lines(self, invoice):
        return invoice.invoice_line_ids.filtered(
            lambda l: l.product_id in (self.red | self.black))

    def _replacement(self, order, source):
        return order.order_line.filtered(lambda l: l.x_replaces_line_id == source)

    def _replacement_notes(self, order, text):
        return order.message_ids.filtered(
            lambda m: 'shipped in place of' in (m.body or '') and text in (m.body or ''))

    def _review_notes(self, order):
        # Posted on the Sales Order, or on the delivery when the bike move
        # has already lost its SO link (unchanged behaviour).
        messages = order.message_ids | order.picking_ids.message_ids
        return messages.filtered(lambda m: 'pricing review needed' in (m.body or ''))

    # -- single-bike combo line: colour swapped in place ------------------

    def test_single_bike_scanned_then_changed_ships_its_accessories(self):
        """Even unlocked, Odoo (sale_stock) refuses a product change on an
        SO line that already has a delivery move, so the SO line is never
        forced. The bike move loses its SO link in Odoo; its battery and
        charger used to be left behind (backorder prompt, Delivered 0) and
        now ship with it."""
        order, delivery = self._order([(self.red, 1)])
        order.action_unlock()
        bike_line = self._line(order, self.red)
        self._scan(delivery, self.lots[self.red][0])
        self._change_colour(delivery, self.red, self.black, scanned=True)

        self.assertEqual(bike_line.product_id, self.red, 'SO line never forced')
        self.assertAlmostEqual(bike_line.price_unit, PRICE, places=2)
        self.assertTrue(self._review_notes(order), 'Accounts asked to review, as before')
        self.assertEqual(len(order.order_line), 3, 'no SO line added')
        self.assertEqual(len(delivery.move_ids.filtered(lambda m: m.state != 'cancel')), 3,
                         'no duplicate move: bike, cells, charger')

        self._scan(delivery, self.lots[self.black][0])
        self.assertFalse(self._validate(delivery), 'battery and charger ship with the bike')
        self.assertEqual(
            delivery.move_line_ids.filtered(lambda ml: ml.product_id == self.black).lot_id,
            self.lots[self.black][0])
        self.assertAlmostEqual(self._line(order, self.pack).qty_delivered, 1)
        self.assertAlmostEqual(self._line(order, self.charger).qty_delivered, 1)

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

    # -- replacement line keeps the agreed combo price (Option A) ---------

    def test_unlocked_single_bike_replacement_line_takes_over_the_order(self):
        order, delivery = self._order([(self.red, 1)])
        red_line = self._line(order, self.red)
        agreed_total = red_line.price_total
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.black][0])
        self.assertFalse(self._validate(delivery))

        black_line = self._replacement(order, red_line)
        self.assertEqual(len(black_line), 1)
        self.assertEqual(black_line.product_id, self.black)
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (0, 0))
        self.assertEqual(red_line.x_change_bike_moved_qty, 1)
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (1, 1))
        self.assertAlmostEqual(black_line.price_unit, PRICE, places=2)
        self.assertEqual(black_line.tax_id, red_line.tax_id)
        self.assertAlmostEqual(black_line.price_total, agreed_total, places=2)
        self.assertAlmostEqual(order.amount_total, agreed_total, places=2)
        self.assertTrue(self._replacement_notes(order, 'moved from the original line'))

        invoice = self._invoice(order)
        bike_lines = self._bike_invoice_lines(invoice)
        self.assertEqual(bike_lines.product_id, self.black, 'only the shipped bike is billed')
        self.assertEqual(bike_lines.quantity, 1)
        self.assertAlmostEqual(invoice.amount_untaxed, PRICE, places=2)
        self.assertAlmostEqual(invoice.amount_total, agreed_total, places=2)
        self.assertEqual(sum(order.order_line.mapped('qty_to_invoice')), 0)
        self.assertNotIn(red_line, order.order_line._trk_reportable())
        self.assertEqual(order.x_trk_stage, 'completed')

    def test_unlocked_partial_delivery_then_backorder_keeps_discount(self):
        order, delivery = self._order([(self.red, 2, PRICE, 5.0)])
        red_line = self._line(order, self.red)
        agreed_total = red_line.price_total
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.black][0])
        self.assertTrue(self._validate(delivery, backorder=True), 'Red unit goes to a backorder')

        black_line = self._replacement(order, red_line)
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (1, 0))
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (1, 1))
        self.assertEqual(black_line.discount, 5.0)
        self.assertAlmostEqual(red_line.price_total + black_line.price_total, agreed_total, delta=0.02)
        first = self._invoice(order)
        self.assertEqual(self._bike_invoice_lines(first).product_id, self.black)

        backorder = order.picking_ids.filtered(lambda p: p.backorder_id == delivery)
        self._scan(backorder, self.lots[self.red][0])
        self.assertFalse(self._validate(backorder))
        second = self._invoice(order)
        self.assertEqual(self._bike_invoice_lines(second).product_id, self.red)
        self.assertEqual(len(self._replacement(order, red_line)), 1, 'no second replacement line')
        self.assertAlmostEqual(first.amount_total + second.amount_total, agreed_total, delta=0.02)
        for line in (red_line, black_line):
            self.assertEqual((line.product_uom_qty, line.qty_delivered, line.qty_invoiced), (1, 1, 1))

    def test_two_changed_units_shipped_in_two_deliveries_share_one_replacement_line(self):
        order, delivery = self._order([(self.red, 3)])
        red_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.black][0])
        self.assertTrue(self._validate(delivery, backorder=True))
        black_line = self._replacement(order, red_line)
        # Only the shipped unit moves now; the other moves when it ships.
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (1, 1))
        self.assertEqual(red_line.product_uom_qty, 2)

        backorder = order.picking_ids.filtered(lambda p: p.backorder_id == delivery)
        self._scan(backorder, self.lots[self.black][1])
        self._scan(backorder, self.lots[self.red][0])
        self.assertFalse(self._validate(backorder))
        self.assertEqual(len(self._replacement(order, red_line)), 1, 'no duplicate replacement line')
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (2, 2))
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (1, 1))
        self.assertEqual(len(order.order_line), 4)
        invoice = self._invoice(order)
        self.assertAlmostEqual(invoice.amount_untaxed, 3 * PRICE, places=2)

    def test_locked_order_prices_the_replacement_but_keeps_ordered_qty(self):
        order, delivery = self._order([(self.red, 2)])
        order.action_lock()
        red_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.red][0])
        self._scan(delivery, self.lots[self.black][0])
        self.assertFalse(self._validate(delivery))

        self.assertTrue(order.locked, 'never unlocked')
        black_line = self._replacement(order, red_line)
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (2, 1))
        self.assertEqual(red_line.x_change_bike_moved_qty, 0)
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (0, 1))
        self.assertAlmostEqual(black_line.price_unit, PRICE, places=2)
        self.assertEqual(black_line.tax_id, red_line.tax_id)
        self.assertTrue(self._replacement_notes(order, 'Accounts review needed'))
        self.assertTrue(self._replacement_notes(order, 'order is locked'))

        invoice = self._invoice(order)
        bike_lines = self._bike_invoice_lines(invoice)
        self.assertEqual(sorted(bike_lines.mapped('quantity')), [1, 1])
        self.assertAlmostEqual(invoice.amount_untaxed, 2 * PRICE, places=2)
        self.assertEqual(red_line.qty_invoiced, 1, 'the undelivered Red unit is not billed')
        self.assertEqual(sum(order.order_line.mapped('qty_to_invoice')), 0)

    def test_colour_already_on_another_line_at_another_price(self):
        order, delivery = self._order([(self.red, 1), (self.black, 1, OTHER_PRICE)])
        red_line = self._line(order, self.red)
        other_black = self._line(order, self.black)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.black][0])
        self._scan(delivery, self.lots[self.black][1])
        self.assertFalse(self._validate(delivery))

        replacement = self._replacement(order, red_line)
        self.assertEqual(len(replacement), 1)
        self.assertNotEqual(replacement, other_black)
        self.assertAlmostEqual(replacement.price_unit, PRICE, places=2, msg='not the other line price')
        self.assertEqual((replacement.product_uom_qty, replacement.qty_delivered), (1, 1))
        self.assertEqual((other_black.product_uom_qty, other_black.qty_delivered), (1, 1))
        self.assertAlmostEqual(other_black.price_unit, OTHER_PRICE, places=2)
        invoice = self._invoice(order)
        self.assertAlmostEqual(invoice.amount_untaxed, PRICE + OTHER_PRICE, places=2)

    def test_invoice_exists_before_the_colour_change(self):
        order, delivery = self._order([(self.red, 2)])
        red_line = self._line(order, self.red)
        agreed_total = red_line.price_total
        self._scan(delivery, self.lots[self.red][0])
        self.assertTrue(self._validate(delivery, backorder=True))
        first = self._invoice(order)
        self.assertEqual(red_line.qty_invoiced, 1)

        backorder = order.picking_ids.filtered(lambda p: p.backorder_id == delivery)
        self._change_colour(backorder, self.red, self.black, scanned=False)
        self._scan(backorder, self.lots[self.black][0])
        self.assertFalse(self._validate(backorder))
        black_line = self._replacement(order, red_line)
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered, red_line.qty_invoiced), (1, 1, 1))
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (1, 1))
        second = self._invoice(order)
        self.assertEqual(self._bike_invoice_lines(second).product_id, self.black)
        self.assertAlmostEqual(first.amount_total + second.amount_total, agreed_total, delta=0.02)
        self.assertEqual(sum(order.order_line.mapped('qty_to_invoice')), 0)

    # -- only scanned bikes count; the agreed price survives qty edits ----

    def _reserved_black_lot(self, picking):
        move = picking.move_ids.filtered(
            lambda m: m.product_id == self.black and m.state not in ('done', 'cancel'))
        return move, move.move_line_ids.lot_id

    def _shipped_notes(self, order):
        return order.message_ids.filtered(lambda m: 'shipped in place of' in (m.body or ''))

    def test_reserved_but_unscanned_changed_bike_stays_on_the_backorder(self):
        order, delivery = self._order([(self.red, 2)])
        red_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.red][0])
        delivery.action_assign()
        black_move, reserved = self._reserved_black_lot(delivery)
        self.assertTrue(reserved, 'precondition: the changed Black bike is reserved')
        self.assertFalse(black_move.picked, 'precondition: ... but not scanned')

        self.assertTrue(self._validate(delivery, backorder=True))
        self.assertFalse(self._replacement(order, red_line), 'no line before the bike ships')
        self.assertEqual(red_line.product_uom_qty, 2, 'no ordered unit moved yet')
        self.assertFalse(self._shipped_notes(order), 'no "shipped" note yet')
        self.assertNotEqual(black_move.state, 'done')
        self.assertFalse(black_move.sale_line_id)
        backorder = order.picking_ids.filtered(lambda p: p.backorder_id == delivery)
        self.assertIn(black_move, backorder.move_ids)

        self._scan(backorder, reserved[:1])
        self.assertFalse(self._validate(backorder))
        black_line = self._replacement(order, red_line)
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (1, 1))
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (1, 1))
        self.assertEqual(len(self._shipped_notes(order)), 1)
        invoice = self._invoice(order)
        self.assertAlmostEqual(invoice.amount_untaxed, 2 * PRICE, places=2)

    def test_scanned_and_unscanned_changed_bikes_in_one_delivery(self):
        order, delivery = self._order([(self.red, 3)])
        red_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        delivery.action_assign()
        black_move, reserved = self._reserved_black_lot(delivery)
        self.assertEqual(len(reserved), 2, 'precondition: both Black bikes reserved')
        self._scan(delivery, reserved[0])
        self._scan(delivery, self.lots[self.red][0])

        self.assertTrue(self._validate(delivery, backorder=True))
        black_line = self._replacement(order, red_line)
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (1, 1))
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (2, 1))
        self.assertEqual(len(self._shipped_notes(order)), 1)

        backorder = order.picking_ids.filtered(lambda p: p.backorder_id == delivery)
        self._scan(backorder, reserved[1])
        self.assertFalse(self._validate(backorder))
        self.assertEqual(len(self._replacement(order, red_line)), 1, 'no duplicate replacement line')
        self.assertEqual((black_line.product_uom_qty, black_line.qty_delivered), (2, 2))
        self.assertEqual((red_line.product_uom_qty, red_line.qty_delivered), (1, 1))
        invoice = self._invoice(order)
        self.assertAlmostEqual(invoice.amount_untaxed, 3 * PRICE, places=2)
        self.assertEqual(sum(order.order_line.mapped('qty_to_invoice')), 0)

    def test_replacement_keeps_agreed_price_when_quantity_is_edited(self):
        order, delivery = self._order([(self.red, 2, AGREED, 5.0)])
        red_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.black][0])
        self.assertTrue(self._validate(delivery, backorder=True), 'Red still to ship')
        black_line = self._replacement(order, red_line)
        self.assertAlmostEqual(black_line.technical_price_unit, PRICE, places=2,
                               msg='Odoo\'s own price recorded, so the agreed one counts as manual')

        for qty in (2, 1):  # partly delivered, unlocked, nothing invoiced yet
            black_line.write({'product_uom_qty': qty})
            self.assertAlmostEqual(black_line.price_unit, AGREED, places=2)
            self.assertEqual(black_line.discount, 5.0)
            self.assertEqual(black_line.tax_id, red_line.tax_id)
        invoice = self._invoice(order)
        self.assertAlmostEqual(invoice.amount_untaxed, AGREED * 0.95, places=2)

    def test_locked_replacement_is_never_forced_and_keeps_price_after_unlock(self):
        order, delivery = self._order([(self.red, 2, AGREED, 5.0)])
        order.action_lock()
        red_line = self._line(order, self.red)
        self._change_colour(delivery, self.red, self.black, scanned=False)
        self._scan(delivery, self.lots[self.red][0])
        self._scan(delivery, self.lots[self.black][0])
        self.assertFalse(self._validate(delivery))
        black_line = self._replacement(order, red_line)
        self.assertEqual((black_line.product_uom_qty, black_line.price_unit, black_line.discount),
                         (0, AGREED, 5.0))
        with self.assertRaises(UserError):
            black_line.write({'product_uom_qty': 1})
        self.assertTrue(order.locked)

        order.action_unlock()  # what Accounts would do to tidy the quantities
        black_line.write({'product_uom_qty': 1})
        self.assertAlmostEqual(black_line.price_unit, AGREED, places=2)
        self.assertEqual(black_line.discount, 5.0)
        invoice = self._invoice(order)
        self.assertAlmostEqual(invoice.amount_untaxed, 2 * AGREED * 0.95, places=2)
