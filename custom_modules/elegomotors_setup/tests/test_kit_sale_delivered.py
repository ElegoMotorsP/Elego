# -*- coding: utf-8 -*-
"""sale_mrp: a kit (battery-pack) Sales Order line counts as delivered once
its components ship, while nobody's access widens.

Before sale_mrp was installed every battery-pack line read Delivered 0 even
after its cells had gone out (EGO-SO-00499: 15 cells delivered for 3 packs)."""
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestKitSaleDelivered(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.customer = env['res.partner'].create({'name': 'ZZ Test Kit Customer'})
        cls.cell = env['product.product'].create({
            'name': 'ZZ Test Battery Cell 12V', 'type': 'consu', 'is_storable': True,
        })
        cls.pack = env['product.product'].create({
            'name': 'ZZ Test Battery Pack 60V', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 0.0,
        })
        env['mrp.bom'].create({
            'product_tmpl_id': cls.pack.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'phantom',
            'bom_line_ids': [Command.create({'product_id': cls.cell.id, 'product_qty': 5.0})],
        })
        cls.bike = env['product.product'].create({
            'name': 'ZZ Test Kit Bike', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 50000.0,
        })

    def _confirmed_order(self, packs=3, bikes=0):
        lines = [Command.create({'product_id': self.pack.id, 'product_uom_qty': packs, 'price_unit': 0.0})]
        if bikes:
            lines.append(Command.create({
                'product_id': self.bike.id, 'product_uom_qty': bikes, 'price_unit': 50000.0}))
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'x_actual_salesperson': 'priyanka_sutar',
            'order_line': lines,
        })
        order.state = 'sent'  # skip the actual mail-send flow, not under test here
        order.action_mark_accepted()
        order.action_approve_accounts()
        self.assertEqual(order.state, 'sale')
        return order

    def _deliver(self, order, qty_by_product):
        picking = order.picking_ids.filtered(
            lambda p: p.picking_type_code == 'outgoing' and p.state not in ('done', 'cancel'))
        for move in picking.move_ids:
            move.quantity = qty_by_product.get(move.product_id, 0.0)
            move.picked = True
        picking.with_context(cancel_backorder=False)._action_done()
        return picking

    def _pack_line(self, order):
        return order.order_line.filtered(lambda l: l.product_id == self.pack)

    def test_kit_ships_as_cells(self):
        order = self._confirmed_order(packs=3)
        moves = order.picking_ids.move_ids
        self.assertEqual(moves.product_id, self.cell, 'the pack is still split into cells on delivery')
        self.assertAlmostEqual(sum(moves.mapped('product_uom_qty')), 15.0)

    def test_full_delivery_counts_whole_packs(self):
        order = self._confirmed_order(packs=3)
        self._deliver(order, {self.cell: 15.0})
        line = self._pack_line(order)
        self.assertAlmostEqual(line.qty_delivered, 3.0)
        self.assertAlmostEqual(line.x_trk_gross_delivered_qty, 3.0, 'SO Tracking counts packs, not cells')
        self.assertAlmostEqual(line.x_trk_pending_dispatch_qty, 0.0)
        self.assertEqual(line.x_trk_delivery_status, 'Delivered')

    def test_partial_delivery_counts_only_complete_packs(self):
        order = self._confirmed_order(packs=3)
        self._deliver(order, {self.cell: 12.0})  # 2 full packs + 2 loose cells
        line = self._pack_line(order)
        self.assertAlmostEqual(line.qty_delivered, 2.0)
        self.assertAlmostEqual(line.x_trk_gross_delivered_qty, 2.0)
        self.assertAlmostEqual(line.x_trk_pending_dispatch_qty, 1.0)
        self.assertEqual(line.x_trk_delivery_status, 'Partial')

    def test_combo_order_bike_line_unchanged(self):
        order = self._confirmed_order(packs=2, bikes=2)
        self._deliver(order, {self.cell: 10.0, self.bike: 2.0})
        bike_line = order.order_line.filtered(lambda l: l.product_id == self.bike)
        self.assertAlmostEqual(bike_line.qty_delivered, 2.0)
        self.assertAlmostEqual(bike_line.x_trk_gross_delivered_qty, 2.0)
        self.assertAlmostEqual(self._pack_line(order).qty_delivered, 2.0)
        self.assertEqual(order.x_trk_delivery_status, 'Delivered')
        self.assertAlmostEqual(order.x_trk_delivered_qty, 4.0)

    def test_zero_price_delivered_pack_is_invoiced_at_zero(self):
        order = self._confirmed_order(packs=2, bikes=2)
        self._deliver(order, {self.cell: 10.0, self.bike: 2.0})
        line = self._pack_line(order)
        self.assertEqual(line.invoice_status, 'to invoice')
        invoice = order._create_invoices()
        pack_inv_line = invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.pack)
        self.assertAlmostEqual(pack_inv_line.quantity, 2.0)
        self.assertAlmostEqual(pack_inv_line.price_subtotal, 0.0)
        invoice.action_post()
        self.assertEqual(line.invoice_status, 'invoiced')
        self.assertEqual(order.invoice_status, 'invoiced')

    def test_sale_mrp_does_not_widen_access(self):
        salesman = new_test_user(self.env, login='zz_kit_salesman', groups='sales_team.group_sale_salesman')
        with self.assertRaises(AccessError):
            self.env['mrp.production'].with_user(salesman).check_access('create')
        with self.assertRaises(AccessError):
            self.env['mrp.production'].with_user(salesman).check_access('write')
        # reading a kit BOM stays allowed so salespeople can quote kits
        self.env['mrp.bom'].with_user(salesman).check_access('read')

        # Manufacturing users already edit Sales Orders as Inventory users
        # (sale_stock's own rule); sale_mrp's extra write rules stay off.
        for xmlid in ('sale_mrp.access_sale_order_manufacturing_user',
                      'sale_mrp.access_sale_order_line_manufacturing_user',
                      'sale_mrp.access_mrp_production_salesman',
                      'sale_mrp.access_mrp_production_workcenter_line_salesman'):
            acl = self.env.ref(xmlid)
            self.assertTrue(acl.perm_read, xmlid)
            self.assertFalse(acl.perm_write or acl.perm_create or acl.perm_unlink, xmlid)
