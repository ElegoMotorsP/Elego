# -*- coding: utf-8 -*-
"""sale_mrp: a kit (battery-pack) Sales Order line counts as delivered once
its cells ship, with no duplicate cell moves and nobody's access widened.

Before sale_mrp every lead-acid pack line read Delivered 0 even after its
cells had gone out (EGO-SO-00499: 15 cells delivered for 3 packs).

Two pack set-ups exist on prod and both are covered:
  - invoiced on delivered quantities (60V32Ah, 72V32Ah)
  - invoiced on ordered quantities (60V42Ah, 60V64Ah)
"""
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
        cls.pack_delivery = cls._pack('ZZ Test Pack 60V32Ah', 'delivery')
        cls.pack_order = cls._pack('ZZ Test Pack 60V42Ah', 'order')
        cls.bike = env['product.product'].create({
            'name': 'ZZ Test Kit Bike', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 49047.62,
        })

    @classmethod
    def _pack(cls, name, policy, cells=5):
        pack = cls.env['product.product'].create({
            'name': name, 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': policy, 'list_price': 0.0,
        })
        cls.env['mrp.bom'].create({
            'product_tmpl_id': pack.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'phantom',
            'bom_line_ids': [Command.create({'product_id': cls.cell.id, 'product_qty': cells})],
        })
        return pack

    def _confirmed_order(self, pack, packs=3, bikes=0):
        lines = []
        if bikes:
            lines.append(Command.create({
                'product_id': self.bike.id, 'product_uom_qty': bikes, 'price_unit': 49047.62}))
        lines.append(Command.create({
            'product_id': pack.id, 'product_uom_qty': packs, 'price_unit': 0.0,
            'x_is_combo_item': bool(bikes)}))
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

    def _open_delivery(self, order):
        return order.picking_ids.filtered(
            lambda p: p.picking_type_code == 'outgoing' and p.state not in ('done', 'cancel'))

    def _deliver(self, order, qty_by_product, backorder=False):
        picking = self._open_delivery(order)
        for move in picking.move_ids:
            move.quantity = qty_by_product.get(move.product_id, 0.0)
            move.picked = True
        picking.with_context(cancel_backorder=not backorder)._action_done()
        return picking

    def _line(self, order, product):
        return order.order_line.filtered(lambda l: l.product_id == product)

    # -- Delivered quantity ---------------------------------------------

    def test_pack_still_ships_as_cells(self):
        order = self._confirmed_order(self.pack_delivery, packs=3)
        moves = self._open_delivery(order).move_ids
        self.assertEqual(moves.product_id, self.cell)
        self.assertAlmostEqual(sum(moves.mapped('product_uom_qty')), 15.0)

    def test_full_delivery_counts_whole_packs(self):
        for pack in (self.pack_delivery, self.pack_order):
            order = self._confirmed_order(pack, packs=3)
            self._deliver(order, {self.cell: 15.0})
            self.assertAlmostEqual(self._line(order, pack).qty_delivered, 3.0, pack.name)

    def test_partial_delivery_counts_complete_packs_and_backorders_the_rest(self):
        order = self._confirmed_order(self.pack_delivery, packs=3)
        self._deliver(order, {self.cell: 12.0}, backorder=True)  # 2 packs + 2 loose cells
        self.assertAlmostEqual(self._line(order, self.pack_delivery).qty_delivered, 2.0)
        backorder = self._open_delivery(order)
        self.assertEqual(len(backorder), 1)
        self.assertAlmostEqual(sum(backorder.move_ids.mapped('product_uom_qty')), 3.0)
        self._deliver(order, {self.cell: 3.0})
        self.assertAlmostEqual(self._line(order, self.pack_delivery).qty_delivered, 3.0)

    def test_bike_line_of_a_combo_is_unchanged(self):
        order = self._confirmed_order(self.pack_order, packs=2, bikes=2)
        self._deliver(order, {self.cell: 10.0, self.bike: 2.0})
        self.assertAlmostEqual(self._line(order, self.bike).qty_delivered, 2.0)
        self.assertAlmostEqual(self._line(order, self.pack_order).qty_delivered, 2.0)

    # -- Invoicing of the 0-priced combo pack ---------------------------

    def _invoice_combo(self, pack):
        order = self._confirmed_order(pack, packs=2, bikes=2)
        before = self._line(order, pack).invoice_status
        self._deliver(order, {self.cell: 10.0, self.bike: 2.0})
        line = self._line(order, pack)
        self.assertEqual(line.invoice_status, 'to invoice')
        invoice = order._create_invoices()
        inv_line = invoice.invoice_line_ids.filtered(lambda l: l.product_id == pack)
        self.assertAlmostEqual(inv_line.quantity, 2.0)
        self.assertAlmostEqual(inv_line.price_subtotal, 0.0)
        self.assertTrue(inv_line.x_is_combo_item)
        bike_inv = invoice.invoice_line_ids.filtered(lambda l: l.product_id == self.bike)
        self.assertAlmostEqual(bike_inv.price_subtotal, 2 * 49047.62, places=2)
        invoice.action_post()
        self.assertEqual(order.invoice_status, 'invoiced')
        return before

    def test_delivery_policy_pack_is_invoiced_at_zero_after_delivery(self):
        before = self._invoice_combo(self.pack_delivery)
        self.assertEqual(before, 'no', 'nothing to invoice for the pack before its cells ship')

    def test_order_policy_pack_is_invoiced_at_zero(self):
        before = self._invoice_combo(self.pack_order)
        self.assertEqual(before, 'to invoice', 'ordered-qty pack is invoiceable as soon as confirmed')

    # -- Orders shipped before kits were counted ------------------------

    def _shipped_before_kit_count(self, pack, cells, packs=2):
        """A combo delivered and invoiced while Delivered stayed 0 for kits."""
        order = self._confirmed_order(pack, packs=packs, bikes=packs)
        self._deliver(order, {self.cell: cells * packs, self.bike: packs})
        line = self._line(order, pack)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE sale_order_line SET qty_delivered = 0, qty_to_invoice = "
            "CASE WHEN id = %s AND %s THEN 0 ELSE qty_to_invoice END, "
            "invoice_status = CASE WHEN id = %s AND %s THEN 'no' ELSE invoice_status END "
            "WHERE id = %s",
            (line.id, pack.invoice_policy == 'delivery',
             line.id, pack.invoice_policy == 'delivery', line.id))
        self.env.invalidate_all()
        invoice = order._create_invoices()
        invoice.action_post()
        return order, line

    def test_catch_up_completes_invoiced_orders_for_every_pack_size(self):
        for cells in (4, 5, 6, 10):
            pack = self._pack('ZZ Test Pack %s cells' % cells, 'delivery', cells=cells)
            order, line = self._shipped_before_kit_count(pack, cells)
            self.assertAlmostEqual(line.qty_delivered, 0.0)
            self.assertNotEqual(order.x_trk_stage, 'completed')

            self.env['sale.order.line']._ego_catch_up_kit_lines()

            self.assertAlmostEqual(line.qty_delivered, 2.0, msg=cells)
            self.assertAlmostEqual(line.qty_invoiced, 0.0, msg='posted invoice untouched')
            self.assertAlmostEqual(line.qty_to_invoice, 0.0, msg=cells)
            self.assertEqual(line.invoice_status, 'invoiced')
            self.assertEqual(order.invoice_status, 'invoiced')
            self.assertEqual(order.x_trk_stage, 'completed')
            self.assertEqual(len(order.invoice_ids), 1)

    def test_catch_up_keeps_an_uninvoiced_order_waiting_for_its_invoice(self):
        order = self._confirmed_order(self.pack_delivery, packs=2, bikes=2)
        self._deliver(order, {self.cell: 10.0, self.bike: 2.0})
        self.env['sale.order.line']._ego_catch_up_kit_lines()
        line = self._line(order, self.pack_delivery)
        self.assertAlmostEqual(line.x_ego_settled_qty, 0.0)
        self.assertEqual(line.invoice_status, 'to invoice')

    def test_new_delivery_needs_no_catch_up(self):
        """Guard against the fault returning: a kit counts by itself."""
        self.assertEqual(
            self.env['ir.module.module'].sudo().search([('name', '=', 'sale_mrp')]).state,
            'installed')
        for cells in (4, 5, 6, 10):
            pack = self._pack('ZZ Test New Pack %s cells' % cells, 'delivery', cells=cells)
            order = self._confirmed_order(pack, packs=2, bikes=2)
            self._deliver(order, {self.cell: cells * 2, self.bike: 2.0})
            self.assertAlmostEqual(self._line(order, pack).qty_delivered, 2.0, msg=cells)
            order._create_invoices().action_post()
            self.assertEqual(order.x_trk_stage, 'completed')

    # -- No duplicate cell moves on confirmed orders --------------------

    def test_relaunching_procurement_adds_no_cells(self):
        order = self._confirmed_order(self.pack_delivery, packs=3)
        moves_before = order.picking_ids.move_ids
        order.order_line._action_launch_stock_rule()
        self.assertEqual(order.picking_ids.move_ids, moves_before, 'no second set of cells')

    def test_raising_pack_qty_adds_only_the_extra_cells(self):
        order = self._confirmed_order(self.pack_delivery, packs=3)
        self._line(order, self.pack_delivery).product_uom_qty = 4
        cells = order.picking_ids.move_ids.filtered(lambda m: m.state != 'cancel')
        self.assertAlmostEqual(sum(cells.mapped('product_uom_qty')), 20.0, '15 + 5, not 15 + 20')

    # -- Access ---------------------------------------------------------

    def test_sale_mrp_does_not_widen_access(self):
        salesman = new_test_user(self.env, login='zz_kit_salesman', groups='sales_team.group_sale_salesman')
        for perm in ('read', 'create', 'write'):
            with self.assertRaises(AccessError, msg=perm):
                self.env['mrp.production'].with_user(salesman).check_access(perm)
        # reading a kit BOM stays allowed so a quotation can recognise a kit
        self.env['mrp.bom'].with_user(salesman).check_access('read')
        self.env['mrp.bom.line'].with_user(salesman).check_access('read')

        for xmlid, readable in (
            ('sale_mrp.access_mrp_production_salesman', False),
            ('sale_mrp.access_mrp_production_workcenter_line_salesman', False),
            ('sale_mrp.access_sale_order_manufacturing_user', True),
            ('sale_mrp.access_sale_order_line_manufacturing_user', True),
        ):
            acl = self.env.ref(xmlid)
            self.assertEqual(acl.perm_read, readable, xmlid)
            self.assertFalse(acl.perm_write or acl.perm_create or acl.perm_unlink, xmlid)
