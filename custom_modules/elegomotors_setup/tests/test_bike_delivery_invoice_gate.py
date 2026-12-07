# -*- coding: utf-8 -*-
"""Invoice gate after a partial bike delivery (Connect E2E D9, SO 682).

Store scans 1 of 3 bikes and validates with a backorder; the backorder is
scanned and validated later. The Sales Order must then be invoiceable: each
delivery is judged on the units it actually shipped. Before the fix the first
delivery kept "Bike Serials Scanned" = False for ever (the flag was worked out
against the pre-split demand of 3), and Create Invoice refused the order.

Runs as Amit (Store) - the scan/validate gates are skipped under sudo, which
is what TransactionCase's env is. Needs the Enterprise stock_barcode module
(qty_done on move lines), like elegomotors_setup itself.

    odoo-bin -d <db> -u elegomotors_setup --test-enable --test-tags /elegomotors_setup:TestBikeDeliveryInvoiceGate --stop-after-init
"""
from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBikeDeliveryInvoiceGate(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.amit = env.ref('elegomotors_setup.user_ego_amit', raise_if_not_found=False)
        cls.fg = env.ref('elegomotors_setup.location_ego_fg', raise_if_not_found=False)
        tmpl = env['product.template'].create({
            'name': 'ZZ D9 Test Bike', 'type': 'consu', 'is_storable': True,
            'tracking': 'serial', 'x_is_ego_bike': True, 'x_serial_prefix': 'ZZD9',
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 24490.0,
        })
        cls.bike = tmpl.product_variant_id
        cls.lots = env['stock.lot'].create([
            {'name': f'ZZD9-TEST-{n}', 'product_id': cls.bike.id} for n in (1, 2, 3)
        ])
        if cls.fg:
            for lot in cls.lots:
                env['stock.quant']._update_available_quantity(cls.bike, cls.fg, 1, lot_id=lot)
        cls.dealer = env['res.partner'].create({'name': 'ZZ D9 Test Dealer'})

    def setUp(self):
        super().setUp()
        if not (self.amit and self.fg):
            self.skipTest('ElegoMotors users/locations not loaded')
        if 'qty_done' not in self.env['stock.move.line']._fields:
            self.skipTest('needs stock_barcode (qty_done on move lines)')
        self.order = self.env['sale.order'].create({
            'partner_id': self.dealer.id,
            'x_actual_salesperson': 'priyanka_sutar',
            'order_line': [Command.create({
                'product_id': self.bike.id, 'product_uom_qty': 3, 'price_unit': 24490.0,
            })],
        })
        self.order.action_confirm()
        if self.order.pending_approval:
            self.order.action_approve_accounts()
        self.delivery = self.order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        self.assertEqual(len(self.delivery), 1)
        # Amit validates deliveries in production; make sure he is in whatever
        # group this database restricts the delivery type to.
        group = self.delivery.picking_type_id.group_id
        if group:
            group.users = [Command.link(self.amit.id)]

    def _scan(self, picking, lot):
        result = picking.with_user(self.amit)._scan_bike_unit(lot.name)
        self.assertTrue(result['success'], result['message'])

    def _validate(self, picking, backorder=True):
        res = picking.with_user(self.amit).button_validate()
        if isinstance(res, dict) and res.get('res_model') == 'stock.backorder.confirmation':
            wizard = self.env['stock.backorder.confirmation'].with_user(self.amit).with_context(
                **res['context']).create({})
            if backorder:
                wizard.process()
            else:
                wizard.process_cancel_backorder()
        self.assertEqual(picking.state, 'done')

    def test_partial_delivery_with_backorder_can_be_invoiced(self):
        first = self.delivery
        self._scan(first, self.lots[0])
        self.assertFalse(first.x_bike_serials_scanned, '1 of 3 scanned: not complete yet')
        self._validate(first, backorder=True)

        backorder = self.order.picking_ids.filtered(lambda p: p.backorder_id == first)
        self.assertEqual(len(backorder), 1)
        self.assertTrue(
            first.x_bike_serials_scanned,
            'the validated delivery shipped only its scanned unit, so it counts as scanned',
        )
        self.assertEqual(first.move_ids.filtered(lambda m: m.state == 'done').quantity, 1)

        # The delivered bike can be invoiced while the backorder is still open
        # (GST: invoice at delivery).
        first_invoice = self.order.with_user(self.amit)._create_invoices()
        self.assertEqual(first_invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.bike).quantity, 1)

        self._scan(backorder, self.lots[1])
        self._scan(backorder, self.lots[2])
        self.assertTrue(backorder.x_bike_serials_scanned)
        self._validate(backorder)

        # The rest is invoiced once the backorder ships.
        second_invoice = self.order.with_user(self.amit)._create_invoices()
        self.assertEqual(second_invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.bike).quantity, 2)

    def test_nothing_delivered_yet_cannot_be_invoiced(self):
        with self.assertRaises(UserError):
            self.order.with_user(self.amit)._create_invoices()

    def test_partial_delivery_without_backorder_counts_what_shipped(self):
        first = self.delivery
        self._scan(first, self.lots[0])
        self._validate(first, backorder=False)
        self.assertTrue(first.x_bike_serials_scanned)
        invoice = self.order.with_user(self.amit)._create_invoices()
        self.assertEqual(invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.bike).quantity, 1)

    def test_split_delivery_validated_before_the_fix_is_judged_on_what_shipped(self):
        """SO 682 on staging: the first delivery was validated before the flag
        was set on validation, so it is stored False. The gate still lets the
        order through because the delivery is part of a backorder chain and
        its shipped unit carries a serial."""
        first = self.delivery
        self._scan(first, self.lots[0])
        self._validate(first)
        first.x_bike_serials_scanned = False  # as stored on staging before the fix
        backorder = self.order.picking_ids.filtered(lambda p: p.backorder_id == first)
        self._scan(backorder, self.lots[1])
        self._scan(backorder, self.lots[2])
        self._validate(backorder)
        self.assertTrue(first._ego_bike_serials_ok_for_invoice())
        self.assertTrue(self.order.with_user(self.amit)._create_invoices())

    def test_unscanned_delivery_still_cannot_validate(self):
        with self.assertRaises(UserError):
            self.delivery.with_user(self.amit).button_validate()
