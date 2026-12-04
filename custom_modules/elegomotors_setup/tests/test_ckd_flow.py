# -*- coding: utf-8 -*-
"""CKD kit purchasing end to end: kit approval, frozen allocation, GRN parts,
kit pricing (full and short delivery), PO tracking, Bill of Entry landed cost
and the reconciliation. Runs on every Odoo.sh build."""
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCkdFlow(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        cls.category = env['product.category'].create({
            'name': 'ZZ Test CKD parts',
            'property_cost_method': 'average',
            'property_valuation': 'manual_periodic',
        })
        Product = env['product.product']

        def part(name):
            return Product.create({
                'name': name, 'type': 'consu', 'is_storable': True,
                'categ_id': cls.category.id, 'purchase_ok': True,
            })

        cls.chassis = part('ZZ Test Chassis Red')      # 1 per kit, 50%
        cls.motor = part('ZZ Test Motor')              # 1 per kit, 30%
        cls.suspension = part('ZZ Test Rear Suspension')  # 2 per kit, 20%
        cls.kit = Product.create({
            'name': 'ZZ Test CKD Kit Red', 'type': 'consu', 'is_storable': False,
            'purchase_ok': True,
        })
        cls.bom = env['mrp.bom'].create({
            'product_tmpl_id': cls.kit.product_tmpl_id.id,
            'type': 'phantom',
            'product_qty': 1.0,
            'x_is_ckd_kit': True,
            'bom_line_ids': [
                Command.create({'product_id': cls.chassis.id, 'product_qty': 1.0, 'cost_share': 50.0}),
                Command.create({'product_id': cls.motor.id, 'product_qty': 1.0, 'cost_share': 30.0}),
                Command.create({'product_id': cls.suspension.id, 'product_qty': 2.0, 'cost_share': 20.0}),
            ],
        })
        cls.vendor = env['res.partner'].create({'name': 'ZZ Test CKD Vendor'})
        cls.warehouse = env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)

    # ------------------------------------------------------------------ helpers

    def _po(self, kits=10, price=1000.0):
        return self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [Command.create({
                'product_id': self.kit.id, 'product_qty': kits, 'price_unit': price,
                'name': self.kit.name,
            })],
        })

    def _approved_confirmed_po(self, kits=10, price=1000.0):
        self.bom.action_approve_cost_share()
        po = self._po(kits, price)
        po.button_confirm()
        return po

    def _grn(self, po, drop_links=True, picking_type=None):
        """A receipt filled the way the GRN screen does: the picker's parts —
        with the PO link fields dropped, as the web client drops them."""
        Picking = self.env['stock.picking']
        picking_type = picking_type or self.warehouse.in_type_id
        dest = (picking_type.default_location_dest_id
                if picking_type != self.warehouse.in_type_id and picking_type.default_location_dest_id
                else self.warehouse.lot_stock_id)
        draft = Picking.new({
            'picking_type_id': picking_type.id,
            'partner_id': self.vendor.id,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': dest.id,
            'x_source_po_id': po.id,
        })
        draft._onchange_x_source_po_id()
        parts = []
        for move in draft.move_ids_without_package:
            vals = {
                'name': move.name, 'product_id': move.product_id.id,
                'product_uom': move.product_uom.id, 'product_uom_qty': move.product_uom_qty,
                'location_id': draft.location_id.id, 'location_dest_id': draft.location_dest_id.id,
                'picking_type_id': picking_type.id,
            }
            if not drop_links:
                vals.update({
                    'purchase_line_id': move.purchase_line_id.id,
                    'bom_line_id': move.bom_line_id.id,
                    'cost_share': move.cost_share,
                })
            parts.append(Command.create(vals))
        return Picking.create({
            'picking_type_id': picking_type.id,
            'partner_id': self.vendor.id,
            'location_id': draft.location_id.id,
            'location_dest_id': draft.location_dest_id.id,
            'x_source_po_id': po.id,
            'move_ids_without_package': parts,
        })

    def _receive(self, picking, quantities=None, cancel_remainder=False):
        picking.action_confirm()
        for move in picking.move_ids:
            move.quantity = (quantities or {}).get(move.product_id, move.product_uom_qty)
            move.picked = True
        picking.with_context(cancel_backorder=cancel_remainder)._action_done()

    def _value(self, picking_moves, product):
        layers = self.env['stock.valuation.layer'].search([
            ('stock_move_id', 'in', picking_moves.ids), ('product_id', '=', product.id),
        ])
        return sum(layers.mapped('value'))

    # -------------------------------------------------------------------- tests

    def test_kit_needs_approval_before_po_confirm(self):
        po = self._po()
        with self.assertRaises(UserError):
            po.button_confirm()
        self.bom.action_approve_cost_share()
        po.button_confirm()
        self.assertEqual(po.state, 'purchase')
        alloc = po.order_line._ckd_allocation()
        self.assertTrue(alloc, 'The allocation is frozen when the PO is confirmed')
        self.assertEqual(alloc.version, 1)
        self.assertAlmostEqual(alloc.total_share, 100.0)

    def test_total_must_be_100_to_approve(self):
        self.bom.bom_line_ids[0].cost_share = 40.0   # 40 + 30 + 20 = 90
        with self.assertRaises(UserError):
            self.bom.action_approve_cost_share()

    def test_editing_a_part_withdraws_approval_but_po_keeps_frozen_copy(self):
        po = self._approved_confirmed_po()
        self.assertTrue(self.bom.x_cost_share_approved)
        # change the live BoM after the PO was confirmed
        self.bom.bom_line_ids.filtered(lambda l: l.product_id == self.chassis).cost_share = 40.0
        self.bom.bom_line_ids.filtered(lambda l: l.product_id == self.motor).cost_share = 40.0
        self.assertFalse(self.bom.x_cost_share_approved, 'Editing withdraws the approval')
        shares = po.order_line._ckd_allocation()._shares_by_product()
        self.assertAlmostEqual(shares[self.chassis.id], 50.0)
        self.assertAlmostEqual(shares[self.motor.id], 30.0)

    def test_ordinary_kit_is_not_blocked(self):
        """A phantom BoM that is not a CKD kit (e.g. a battery pack) keeps working."""
        plain = self.env['product.product'].create({'name': 'ZZ Plain Kit', 'type': 'consu', 'is_storable': False})
        self.env['mrp.bom'].create({
            'product_tmpl_id': plain.product_tmpl_id.id, 'type': 'phantom', 'product_qty': 1.0,
            'bom_line_ids': [Command.create({'product_id': self.chassis.id, 'product_qty': 1.0})],
        })
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [Command.create({
                'product_id': plain.id, 'product_qty': 1, 'price_unit': 10.0, 'name': plain.name})],
        })
        po.button_confirm()
        self.assertEqual(po.state, 'purchase')

    def test_grn_picker_lists_the_parts_not_the_kit(self):
        po = self._approved_confirmed_po(kits=10)
        draft = self.env['stock.picking'].new({
            'picking_type_id': self.warehouse.in_type_id.id,
            'partner_id': self.vendor.id,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': self.warehouse.lot_stock_id.id,
            'x_source_po_id': po.id,
        })
        draft._onchange_x_source_po_id()
        wanted = {self.chassis: 10.0, self.motor: 10.0, self.suspension: 20.0}
        got = {m.product_id: m.product_uom_qty for m in draft.move_ids_without_package}
        self.assertEqual(got, wanted)

    def test_server_links_dropped_part_fields(self):
        po = self._approved_confirmed_po(kits=10)
        picking = self._grn(po, drop_links=True)
        line = po.order_line
        for move in picking.move_ids:
            self.assertEqual(move.purchase_line_id, line, 'Part is tied to the kit PO line')
            self.assertTrue(move.bom_line_id)
        shares = {m.product_id: m.cost_share for m in picking.move_ids}
        self.assertAlmostEqual(shares[self.chassis], 50.0)
        self.assertAlmostEqual(shares[self.motor], 30.0)
        self.assertAlmostEqual(shares[self.suspension], 20.0)

    # ------------------------------------------- kits that share a part
    # Two kits on one PO usually need some of the same parts. The receipt must
    # keep a move per kit, each tied to its own kit line: tying them all to the
    # first kit's line made Odoo merge them when the GRN was marked To Do (demand
    # summed, Received kept from the first move) and the other kit never counted.

    def _part(self, name):
        return self.env['product.product'].create({
            'name': name, 'type': 'consu', 'is_storable': True,
            'categ_id': self.category.id, 'purchase_ok': True,
        })

    def _kit(self, name, parts):
        """An approved CKD kit; `parts` is [(product, quantity per kit, cost share %)]."""
        kit = self.env['product.product'].create({
            'name': name, 'type': 'consu', 'is_storable': False, 'purchase_ok': True,
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': kit.product_tmpl_id.id, 'type': 'phantom', 'product_qty': 1.0,
            'x_is_ckd_kit': True,
            'bom_line_ids': [
                Command.create({'product_id': p.id, 'product_qty': q, 'cost_share': s})
                for p, q, s in parts
            ],
        })
        bom.action_approve_cost_share()
        return kit

    def _po_of(self, kits_and_quantities, price=1000.0):
        """A confirmed PO with one line per (kit product, quantity)."""
        self.bom.action_approve_cost_share()
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [
                Command.create({
                    'product_id': kit.id, 'product_qty': qty, 'price_unit': price, 'name': kit.name,
                }) for kit, qty in kits_and_quantities
            ],
        })
        po.button_confirm()
        return po

    def _moves_of(self, picking, product):
        return picking.move_ids.filtered(lambda m: m.product_id == product).sorted(
            lambda m: (m.product_uom_qty, m.id))

    def _two_kits_sharing_the_chassis(self, kits_a=3, kits_b=4):
        """Kit A (the class kit: chassis, motor, suspension) and a second kit that
        also needs the chassis."""
        lamp = self._part('ZZ Test Lamp')
        kit_b = self._kit('ZZ Test CKD Kit Blue', [(self.chassis, 1.0, 60.0), (lamp, 2.0, 40.0)])
        return kit_b, lamp, self._po_of([(self.kit, kits_a), (kit_b, kits_b)])

    def test_two_kits_sharing_a_part_keep_one_move_per_kit_after_mark_to_do(self):
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        line_a, line_b = po.order_line
        picking = self._grn(po)          # the web client drops the link fields
        picking.action_confirm()         # "Mark as Todo": Odoo merges identical moves here

        chassis = self._moves_of(picking, self.chassis)
        self.assertEqual(len(chassis), 2, 'One chassis move per kit, not merged into one')
        move_a, move_b = chassis
        self.assertEqual((move_a.product_uom_qty, move_b.product_uom_qty), (3.0, 4.0))
        # Received is what was asked for on each move, so nothing is lost
        self.assertEqual((move_a.x_qty_received, move_b.x_qty_received), (3.0, 4.0))
        self.assertEqual(move_a.purchase_line_id, line_a)
        self.assertEqual(move_b.purchase_line_id, line_b)
        self.assertEqual(move_a.bom_line_id.bom_id.product_tmpl_id, self.kit.product_tmpl_id)
        self.assertEqual(move_b.bom_line_id.bom_id.product_tmpl_id, kit_b.product_tmpl_id)
        self.assertAlmostEqual(move_a.cost_share, 50.0)
        self.assertAlmostEqual(move_b.cost_share, 60.0)
        # parts that only one kit needs are unaffected
        self.assertEqual(self._moves_of(picking, self.motor).purchase_line_id, line_a)
        self.assertEqual(self._moves_of(picking, lamp).purchase_line_id, line_b)

    def test_two_kits_sharing_a_part_are_both_received_and_counted(self):
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        line_a, line_b = po.order_line
        picking = self._grn(po)
        self._receive(picking)

        self.assertEqual(sum(self._moves_of(picking, self.chassis).mapped('quantity')), 7.0)
        self.assertAlmostEqual(line_a.qty_received, 3.0, msg='Kit A is fully received')
        self.assertAlmostEqual(line_b.qty_received, 4.0, msg='Kit B is fully received, not left pending')
        po.invalidate_recordset()
        self.assertAlmostEqual(po.x_trk_received_qty, 7.0)
        self.assertAlmostEqual(po.x_trk_pending_qty, 0.0)

    def test_reconciliation_merges_a_part_shared_by_two_kits(self):
        """The reconciliation screen (elegomotors.ckd.reconciliation) is one row
        per PART, not per kit: the chassis shared by Kit A and Kit B must show
        up ONCE, with ordered/received summed across both kits — not as two
        separate rows the way the two kits' own moves correctly stay."""
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        self._receive(picking)

        self.env['elegomotors.ckd.reconciliation'].open_for_order(po)
        rec = self.env['elegomotors.ckd.reconciliation'].search(
            [('order_id', '=', po.id)], order='id desc', limit=1)

        chassis_lines = rec.line_ids.filtered(lambda l: l.product_id == self.chassis)
        self.assertEqual(len(chassis_lines), 1, 'one row for the chassis, not one per kit')
        self.assertAlmostEqual(chassis_lines.ordered_qty, 7.0, msg='3 (Kit A) + 4 (Kit B)')
        self.assertAlmostEqual(chassis_lines.received_qty, 7.0)
        self.assertIn(self.kit.name, chassis_lines.kit_names)
        self.assertIn(kit_b.name, chassis_lines.kit_names)
        self.assertEqual(chassis_lines.cost_share, 0.0, 'differs between the two kits (50% vs 60%), left blank')
        self.assertEqual(chassis_lines.note, 'OK')

        # parts only one kit needs are unaffected: still their own single row
        motor_lines = rec.line_ids.filtered(lambda l: l.product_id == self.motor)
        self.assertEqual(len(motor_lines), 1)
        self.assertEqual(motor_lines.kit_names, self.kit.name)
        lamp_lines = rec.line_ids.filtered(lambda l: l.product_id == lamp)
        self.assertEqual(len(lamp_lines), 1)
        self.assertEqual(lamp_lines.kit_names, kit_b.name)
        # total rows: chassis + motor + suspension (Kit A) + lamp (Kit B) = 4, not 5
        self.assertEqual(len(rec.line_ids), 4)

    def test_ckd_merge_group_and_representative(self):
        """A part shared by two kits groups both moves together; the
        representative is the FIRST kit's move (by its line's own order on
        the PO). A part only one kit needs is its own trivial group of one,
        and isn't hidden."""
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        chassis_moves = self._moves_of(picking, self.chassis)
        move_a, move_b = chassis_moves

        group = move_a._ckd_merge_group()
        self.assertEqual(len(group), 2)
        self.assertEqual(move_a._ckd_merge_representative(), move_a, 'first kit by PO line order')
        self.assertEqual(move_b._ckd_merge_representative(), move_a)
        self.assertFalse(move_a.x_ckd_merge_hidden)
        self.assertTrue(move_b.x_ckd_merge_hidden)
        self.assertEqual(move_a.x_ckd_merge_used_in, '%s, %s' % (self.kit.name, kit_b.name))
        self.assertAlmostEqual(move_a.x_ckd_merge_total_demand, 7.0, msg='3 (Kit A) + 4 (Kit B)')
        # hidden row still reports its own plain figures, unaffected
        self.assertAlmostEqual(move_b.x_ckd_merge_total_demand, 4.0)

        lamp_move = self._moves_of(picking, lamp)
        self.assertEqual(len(lamp_move._ckd_merge_group()), 1, 'only Kit B needs the lamp')
        self.assertFalse(lamp_move.x_ckd_merge_hidden)
        self.assertEqual(lamp_move.x_ckd_merge_used_in, lamp_move.description_bom_line)

    def test_ckd_merge_received_distributes_in_kit_order_shortfall_on_last(self):
        """Entering a combined Received on the representative row fills each
        kit's own move in PO-line order — a shortfall lands on the LAST kit
        in line, an over-receipt is absorbed there too."""
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        move_a, move_b = self._moves_of(picking, self.chassis)

        move_a.x_ckd_merge_received_input = 5.0  # less than the 7 demanded
        self.assertAlmostEqual(move_a.x_qty_received, 3.0, msg='Kit A (first in line) filled in full')
        self.assertAlmostEqual(move_b.x_qty_received, 2.0, msg='Kit B gets what is left: 5 - 3')
        self.assertAlmostEqual(move_a.x_ckd_merge_received_input, 5.0, msg='still reads back what was typed')

        move_a.x_ckd_merge_received_input = 9.0  # more than the 7 demanded
        self.assertAlmostEqual(move_a.x_qty_received, 3.0, msg='Kit A never gets more than its own demand')
        self.assertAlmostEqual(move_b.x_qty_received, 6.0, msg='Kit B (last in line) absorbs the extra 2')

    def test_ckd_merge_qc_passed_capped_per_kit_by_its_own_received(self):
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        move_a, move_b = self._moves_of(picking, self.chassis)
        move_a.x_ckd_merge_received_input = 7.0
        move_a.x_ckd_merge_qc_passed_input = 5.0
        self.assertAlmostEqual(move_a.x_qty_qc_passed, 3.0, msg='Kit A fully passed (its own received is 3)')
        self.assertAlmostEqual(move_b.x_qty_qc_passed, 2.0, msg='Kit B gets the remaining 2 of the 5 passed')

    def test_ckd_merge_qc_failed_and_final_are_group_totals_on_the_representative(self):
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        move_a, move_b = self._moves_of(picking, self.chassis)
        move_a.x_ckd_merge_received_input = 7.0
        move_a.x_ckd_merge_qc_passed_input = 5.0
        picking.x_gate_entry_state = 'ready'
        self.assertAlmostEqual(move_a.x_qty_qc_failed, 2.0, msg='group received 7 - group passed 5')
        self.assertAlmostEqual(move_a.x_qty_final, 5.0)
        # the hidden row still carries its own share, not the group total
        self.assertAlmostEqual(move_b.x_qty_qc_failed, move_b.x_qty_received - move_b.x_qty_qc_passed)
        self.assertAlmostEqual(move_b.x_qty_final, move_b.x_qty_qc_passed)

    def test_ckd_merge_excludes_lot_tracked_products(self):
        """A CKD part that itself needs a serial/lot is never grouped, even
        when a kit shares it with another — merging it would get in the way
        of assigning each physical unit its own serial."""
        tracked = self._part('ZZ Test Tracked Part')
        tracked.tracking = 'serial'
        kit_b = self._kit('ZZ Test CKD Kit Blue', [(tracked, 1.0, 60.0), (self.motor, 1.0, 40.0)])
        self.bom.bom_line_ids.filtered(lambda l: l.product_id == self.chassis).product_id = tracked
        self.bom.bom_line_ids.filtered(lambda l: l.product_id == tracked).cost_share = 50.0
        self.bom.bom_line_ids.filtered(lambda l: l.product_id == self.motor).cost_share = 30.0
        self.bom.action_approve_cost_share()
        po = self._po_of([(self.kit, 3), (kit_b, 4)])
        picking = self._grn(po)
        moves = self._moves_of(picking, tracked)
        self.assertEqual(len(moves), 2, 'still one move per kit, shared part or not')
        for move in moves:
            self.assertEqual(len(move._ckd_merge_group()), 0, 'lot-tracked product is never merged')
            self.assertFalse(move.x_ckd_merge_hidden)

    def test_three_kits_sharing_a_part_each_get_their_own_move(self):
        lamp = self._part('ZZ Test Lamp')
        kit_b = self._kit('ZZ Test CKD Kit Blue', [(self.chassis, 1.0, 60.0), (lamp, 2.0, 40.0)])
        kit_c = self._kit('ZZ Test CKD Kit Green', [(self.chassis, 2.0, 70.0), (lamp, 1.0, 30.0)])
        # chassis needed: 5 for A, 5 for B (the same quantity twice), 2 x 2 = 4 for C
        po = self._po_of([(self.kit, 5), (kit_b, 5), (kit_c, 2)])
        line_a, line_b, line_c = po.order_line
        picking = self._grn(po)
        picking.action_confirm()

        chassis = picking.move_ids.filtered(lambda m: m.product_id == self.chassis).sorted('id')
        self.assertEqual(len(chassis), 3)
        self.assertEqual([m.purchase_line_id.id for m in chassis], [line_a.id, line_b.id, line_c.id])
        self.assertEqual([m.product_uom_qty for m in chassis], [5.0, 5.0, 4.0])
        self._receive(picking)
        self.assertEqual(
            [line_a.qty_received, line_b.qty_received, line_c.qty_received], [5.0, 5.0, 2.0])

    def test_short_first_receipt_leaves_the_rest_to_the_kit_still_waiting(self):
        kit_b, lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        line_a, line_b = po.order_line
        first = self._grn(po)
        # only 2 chassis arrive for each kit
        self._receive(first, {self.chassis: 2.0}, cancel_remainder=True)

        second = self._grn(po)
        chassis = self._moves_of(second, self.chassis)
        self.assertEqual([m.product_uom_qty for m in chassis], [1.0, 2.0],
                         'The next GRN asks for what is still to come: 3-2 for A, 4-2 for B')
        self.assertEqual(chassis[0].purchase_line_id, line_a)
        self.assertEqual(chassis[1].purchase_line_id, line_b)
        self._receive(second)
        self.assertAlmostEqual(line_a.qty_received, 3.0)
        self.assertAlmostEqual(line_b.qty_received, 4.0)

    def test_moves_merged_on_a_receipt_add_up_received_and_qc_passed(self):
        """Safety net: when Odoo does merge two moves of one receipt, Received and
        QC Passed are added up like the demand, not kept from the first move."""
        po = self._approved_confirmed_po(kits=3)
        picking = self._grn(po)                      # chassis x3 for the kit
        self.env['stock.move'].create({              # one more chassis line, x4
            'name': self.chassis.display_name, 'product_id': self.chassis.id,
            'product_uom': self.chassis.uom_id.id, 'product_uom_qty': 4.0,
            'picking_id': picking.id, 'picking_type_id': picking.picking_type_id.id,
            'location_id': picking.location_id.id, 'location_dest_id': picking.location_dest_id.id,
        })
        picking.action_confirm()
        chassis = self._moves_of(picking, self.chassis)
        self.assertEqual(len(chassis), 1, 'Identical moves are merged by Odoo')
        self.assertEqual(chassis.product_uom_qty, 7.0)
        self.assertEqual(chassis.x_qty_received, 7.0, 'Received follows the demand, not the first move')

    def test_the_same_product_on_two_po_lines_keeps_a_move_per_line(self):
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [
                Command.create({'product_id': self.chassis.id, 'product_qty': 3, 'price_unit': 10.0,
                                'name': self.chassis.name}),
                Command.create({'product_id': self.chassis.id, 'product_qty': 4, 'price_unit': 12.0,
                                'name': self.chassis.name}),
            ],
        })
        po.button_confirm()
        line_1, line_2 = po.order_line
        picking = self._grn(po)
        picking.action_confirm()
        moves = self._moves_of(picking, self.chassis)
        self.assertEqual([m.product_uom_qty for m in moves], [3.0, 4.0])
        self.assertEqual([m.purchase_line_id.id for m in moves], [line_1.id, line_2.id])
        self._receive(picking)
        self.assertEqual([line_1.qty_received, line_2.qty_received], [3.0, 4.0])

    def test_full_receipt_values_parts_by_share_and_po_tracking(self):
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking)
        moves = picking.move_ids
        self.assertAlmostEqual(self._value(moves, self.chassis), 5000.0, places=2)
        self.assertAlmostEqual(self._value(moves, self.motor), 3000.0, places=2)
        self.assertAlmostEqual(self._value(moves, self.suspension), 2000.0, places=2)
        self.assertAlmostEqual(po.order_line.qty_received, 10.0)
        # tracking report
        po.invalidate_recordset()
        self.assertAlmostEqual(po.x_trk_po_qty, 10.0)
        self.assertAlmostEqual(po.x_trk_received_qty, 10.0)
        self.assertAlmostEqual(po.x_trk_pending_qty, 0.0)
        self.assertAlmostEqual(po.x_trk_stock_qty, 10.0)
        self.assertEqual(po.x_trk_stage, 'completed')
        self.assertIn(picking.name, po.x_trk_grn_refs)

    def test_short_delivery_is_valued_at_what_arrived(self):
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 6.0, self.motor: 6.0, self.suspension: 12.0},
                      cancel_remainder=True)
        done = picking.move_ids.filtered(lambda m: m.state == 'done')
        # 6 kits' worth: 6 x 1000 x share — NOT the whole 10 kits spread over the parts that came
        self.assertAlmostEqual(self._value(done, self.chassis), 3000.0, places=2)
        self.assertAlmostEqual(self._value(done, self.motor), 1800.0, places=2)
        self.assertAlmostEqual(self._value(done, self.suspension), 1200.0, places=2)
        po.invalidate_recordset()
        self.assertAlmostEqual(po.x_trk_received_qty, 6.0)
        self.assertAlmostEqual(po.x_trk_pending_qty, 4.0)
        self.assertEqual(po.x_trk_stage, 'partial')

    def _kit_received(self, po):
        """Received of the kit line as the PO form shows it, as PO Tracking works it
        out for the same line, and the PO's own tracking total (one line on the PO)."""
        po.invalidate_recordset()
        line = po.order_line
        tracking = po._trk_line_figures(line, po._trk_gate_entry_type(), line._ckd_kit_bom())[0]
        return line.qty_received, tracking, po.x_trk_received_qty

    def assertKitReceived(self, po, expected, stage):
        form, tracking, total = self._kit_received(po)
        self.assertAlmostEqual(form, expected, msg='PO form Received, %s' % stage)
        self.assertAlmostEqual(tracking, form, msg='PO Tracking must equal the PO form, %s' % stage)
        self.assertAlmostEqual(total, form, msg='PO Tracking total must equal the PO form, %s' % stage)

    def test_kit_received_counts_only_validated_parts_and_matches_tracking_at_every_stage(self):
        """A GRN that is QC-approved but still waiting for Store to validate it has
        not received anything yet: the PO line must not read fully received (and
        be billable) while nothing is in stock. At every stage the PO form and PO
        Tracking show the same figure."""
        self.kit.product_tmpl_id.purchase_method = 'receive'
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        line = po.order_line
        self.assertKitReceived(po, 0.0, 'PO confirmed')

        picking = self._grn(po)
        self.assertKitReceived(po, 0.0, 'GRN created')

        picking.action_confirm()
        self.assertKitReceived(po, 0.0, 'GRN confirmed')

        # what "Approve QC" leaves behind: the quantity is on the move and it is
        # picked, but the receipt is not validated
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        self.assertKitReceived(po, 0.0, 'quantity picked, receipt not validated')
        self.assertAlmostEqual(line.qty_to_invoice, 0.0, msg='nothing to bill before the GRN is validated')

        picking.with_context(cancel_backorder=True)._action_done()
        self.assertKitReceived(po, 10.0, 'GRN validated')
        self.assertAlmostEqual(line.qty_to_invoice, 10.0)

    def test_kit_received_short_receipt_and_second_grn_match_tracking(self):
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        first = self._grn(po)
        first.action_confirm()
        quantities = {self.chassis: 4.0, self.motor: 6.0, self.suspension: 8.0}
        for move in first.move_ids:
            move.quantity = quantities[move.product_id]
            move.picked = True
        self.assertKitReceived(po, 0.0, 'short receipt typed, not validated')
        first.with_context(cancel_backorder=True)._action_done()
        # chassis 4 of 1/kit, motor 6 of 1/kit, suspension 8 of 2/kit: the scarcest part is 4 kits
        self.assertKitReceived(po, 4.0, 'short receipt validated, remainder cancelled')

        # the next GRN offers what is still to receive of each part and completes the order
        second = self._grn(po)
        offered = {m.product_id: m.product_uom_qty for m in second.move_ids}
        self.assertEqual(offered, {self.chassis: 6.0, self.motor: 4.0, self.suspension: 12.0})
        self.assertKitReceived(po, 4.0, 'second GRN created')
        self._receive(second)
        self.assertKitReceived(po, 10.0, 'second GRN validated')

    def _user(self, login, extra_groups):
        groups = [self.env.ref('base.group_user')] + [self.env.ref(xmlid) for xmlid in extra_groups]
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': login, 'login': login,
            'groups_id': [Command.set([g.id for g in groups])],
        })

    def test_received_threshold_default_keeps_the_strict_scarcest_part_rule(self):
        """At the default threshold (100), a kit with one missing part still
        reads 0 received even though its cost-share-weighted average (80%,
        from chassis + motor alone) would clear any real tolerance — the
        default must not change today's behaviour for every kit that has
        never had its threshold touched."""
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 10.0, self.motor: 10.0, self.suspension: 0.0},
                      cancel_remainder=True)
        self.assertKitReceived(po, 0.0, 'suspension missing entirely, threshold still 100')

    def test_received_threshold_lets_a_short_kit_count_as_received(self):
        """Same short receipt (chassis + motor fully in, suspension entirely
        missing): chassis 50% + motor 30% cost share fully received, 20%
        (suspension) at 0% -> weighted average 80%. An 75% threshold passes
        it; an 85% threshold does not, and the scarcest-part figure (0) is
        unchanged until it does."""
        self.bom.sudo().x_ckd_received_threshold = 75.0
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 10.0, self.motor: 10.0, self.suspension: 0.0},
                      cancel_remainder=True)
        self.assertKitReceived(po, 10.0, 'weighted 80% clears a 75% threshold')
        self.assertAlmostEqual(po.order_line.qty_to_invoice, 10.0,
                                msg='crossing the threshold must also unlock billing')

        self.bom.sudo().x_ckd_received_threshold = 85.0
        self.assertKitReceived(po, 0.0, 'weighted 80% does not clear an 85% threshold; strict rule applies')

    def test_received_threshold_caps_each_part_so_over_delivery_cannot_buy_down_a_short_one(self):
        """Chassis (50% cost share) missing entirely, motor (30%) fully in,
        suspension (20%) over-received 3x (60 of 20). Uncapped, that would
        read 50*0 + 30*1.0 + 20*3.0 = 90% and clear an 85% threshold purely
        on the strength of over-shipped suspensions. Capped at 100% per part,
        it is 50*0 + 30*1.0 + 20*1.0 = 50%, which does not."""
        self.bom.sudo().x_ckd_received_threshold = 85.0
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 0.0, self.motor: 10.0, self.suspension: 60.0},
                      cancel_remainder=True)
        self.assertKitReceived(po, 0.0, 'chassis missing entirely; suspension over-delivery must not compensate')

    def test_received_threshold_recomputes_immediately_on_an_open_po(self):
        """Lowering the threshold to unstick a specific stuck receipt must take
        effect at once, not only after some unrelated write on the PO."""
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 10.0, self.motor: 10.0, self.suspension: 0.0},
                      cancel_remainder=True)
        self.assertKitReceived(po, 0.0, 'before the threshold is lowered')
        self.bom.sudo().x_ckd_received_threshold = 75.0
        self.assertKitReceived(po, 10.0, 'immediately after the threshold is lowered, no other write needed')

    def test_po_still_eligible_for_another_grn_while_a_part_is_short_past_threshold(self):
        """Crossing the Received Threshold marks the kit line fully received
        for billing, but x_receipt_complete (which gates the GRN picker's
        Source PO dropdown, domain x_receipt_complete = False) must stay
        False until the genuinely short part — suspension — actually
        arrives, or the PO could never be offered a follow-up GRN again."""
        self.bom.sudo().x_ckd_received_threshold = 75.0
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 10.0, self.motor: 10.0, self.suspension: 0.0},
                      cancel_remainder=True)
        self.assertKitReceived(po, 10.0, 'weighted 80% clears the 75% threshold')
        po.invalidate_recordset()
        line = po.order_line
        self.assertFalse(
            line._ckd_kit_fully_received(),
            'suspension is still 0 of 20 — the real per-part check must say so')
        self.assertFalse(
            po.x_receipt_complete,
            'a follow-up GRN must stay possible despite the kit reading fully received')

        second = self._grn(po)
        offered = {m.product_id: m.product_uom_qty for m in second.move_ids}
        self.assertEqual(offered, {self.suspension: 20.0},
                          'only the genuinely short part is offered, not chassis/motor again')
        self._receive(second)
        po.invalidate_recordset()
        self.assertTrue(line._ckd_kit_fully_received())
        self.assertTrue(po.x_receipt_complete, 'every part is now actually in')

    def test_po_form_short_parts_message_names_the_part_and_clears_once_complete(self):
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking, quantities={self.chassis: 10.0, self.motor: 10.0, self.suspension: 16.0},
                      cancel_remainder=True)
        po.invalidate_recordset()
        self.assertIn(self.suspension.display_name, po.x_ckd_short_parts_message)
        self.assertIn('4.0', po.x_ckd_short_parts_message, '20 owed - 16 received = 4 still short')
        second = self._grn(po)
        self._receive(second)
        po.invalidate_recordset()
        self.assertFalse(po.x_ckd_short_parts_message, 'nothing left owed once the last part arrives')

    def test_received_threshold_value_must_be_between_0_and_100(self):
        with self.assertRaises(UserError):
            self.bom.sudo().x_ckd_received_threshold = 0.0
        with self.assertRaises(UserError):
            self.bom.sudo().x_ckd_received_threshold = 150.0

    def test_received_threshold_editing_is_permission_gated(self):
        plain = self._user('zz_ckd_threshold_plain', ['purchase.group_purchase_manager'])
        editor = self._user('zz_ckd_threshold_editor', [
            'purchase.group_purchase_manager', 'elegomotors_setup.group_ckd_threshold_editor',
        ])
        with self.assertRaises(AccessError):
            self.bom.with_user(plain).x_ckd_received_threshold = 85.0
        self.bom.with_user(editor).x_ckd_received_threshold = 85.0
        self.assertAlmostEqual(self.bom.x_ckd_received_threshold, 85.0)

    def test_import_flag_follows_the_vendor_country(self):
        home = self.company.account_fiscal_country_id or self.company.country_id
        other = self.env['res.country'].search([('id', '!=', home.id)], limit=1)
        po = self._po()
        self.assertEqual(po.x_po_type, 'domestic')
        self.vendor.country_id = other
        po.invalidate_recordset()
        self.assertEqual(po.x_po_type, 'import')
        self.vendor.country_id = False

    def test_bill_of_entry_landed_cost_and_reconciliation(self):
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po)
        self._receive(picking)
        duty = self.env['product.product'].create({
            'name': 'ZZ Test Customs Duty', 'type': 'service', 'landed_cost_ok': True,
            'split_method_landed_cost': 'by_current_cost_price',
        })
        boe = self.env['elegomotors.bill.of.entry'].create({
            'boe_number': 'TEST-BOE-1',
            'order_ids': [Command.set(po.ids)],
            'picking_ids': [Command.set(picking.ids)],
            'line_ids': [
                Command.create({'kind': 'bcd', 'name': 'BCD', 'product_id': duty.id,
                                'amount': 1000.0, 'capitalise': True}),
                Command.create({'kind': 'igst', 'name': 'IGST', 'amount': 500.0, 'capitalise': False}),
            ],
        })
        self.assertAlmostEqual(boe.capitalised_total, 1000.0)
        self.assertAlmostEqual(boe.igst_total, 500.0)
        boe.action_create_landed_cost()
        self.assertEqual(boe.state, 'landed')
        boe.action_validate_landed_cost()
        self.assertEqual(boe.state, 'done')
        layers = self.env['stock.valuation.layer'].search([
            ('stock_landed_cost_id', '=', boe.landed_cost_id.id)])
        by_product = {l.product_id: l.value for l in layers}
        self.assertAlmostEqual(by_product[self.chassis], 500.0, places=2)
        self.assertAlmostEqual(by_product[self.motor], 300.0, places=2)
        self.assertAlmostEqual(by_product[self.suspension], 200.0, places=2)
        # reconciliation agrees
        self.env['elegomotors.ckd.reconciliation'].open_for_order(po)
        rec = self.env['elegomotors.ckd.reconciliation'].search(
            [('order_id', '=', po.id)], order='id desc', limit=1)
        self.assertAlmostEqual(rec.landed_value, 1000.0, places=2)
        self.assertAlmostEqual(rec.boe_capitalised, 1000.0, places=2)
        self.assertAlmostEqual(rec.landed_difference, 0.0, places=2)
        self.assertAlmostEqual(rec.value_difference, 0.0, places=1)
        self.assertAlmostEqual(rec.inventory_value, 11000.0, places=1)

    def test_wizard_keeps_typed_shares_and_spreads_the_rest(self):
        bike = self.env['product.template'].search([('x_is_ego_bike', '=', True)], limit=1)
        if not bike:
            self.skipTest('No bike model on this database')
        extra = self.env['product.product'].create({
            'name': 'ZZ Test Extra Part', 'type': 'consu', 'is_storable': True,
            'categ_id': self.category.id})
        parts = [
            (self.chassis, 18.0, True),      # typed -> kept
            (self.motor, 15.0, True),        # typed -> kept
            (self.suspension, 0.0, False),   # share the rest
            (extra, 0.0, False),
        ]
        wiz = self.env['elegomotors.ckd.kit.wizard'].create({
            'bike_tmpl_id': bike.id,
            'kit_name': 'ZZ Test Wizard Kit',
            'line_ids': [Command.create({
                'product_id': p.id, 'product_qty': 1.0, 'uom_id': p.uom_id.id,
                'include': True, 'cost_share': share, 'fixed': fixed,
            }) for p, share, fixed in parts],
        })
        wiz.action_spread_rest()
        shares = {l.product_id: l.cost_share for l in wiz.line_ids}
        self.assertAlmostEqual(shares[self.chassis], 18.0)
        self.assertAlmostEqual(shares[self.motor], 15.0)
        self.assertAlmostEqual(shares[self.suspension], 33.5)
        self.assertAlmostEqual(shares[extra], 33.5)
        self.assertAlmostEqual(wiz.total_share, 100.0)
        wiz.action_create()
        bom = self.env['mrp.bom'].search([('product_tmpl_id.name', '=', 'ZZ Test Wizard Kit')])
        self.assertTrue(bom.x_is_ckd_kit)
        self.assertFalse(bom.x_cost_share_approved, 'A new kit waits for approval')
        self.assertAlmostEqual(bom.x_cost_share_total, 100.0)

    def test_spread_rest_refuses_more_than_100(self):
        bike = self.env['product.template'].search([('x_is_ego_bike', '=', True)], limit=1)
        if not bike:
            self.skipTest('No bike model on this database')
        wiz = self.env['elegomotors.ckd.kit.wizard'].create({
            'bike_tmpl_id': bike.id, 'kit_name': 'ZZ Test Wizard Kit 2',
            'line_ids': [
                Command.create({'product_id': self.chassis.id, 'uom_id': self.chassis.uom_id.id,
                                'include': True, 'cost_share': 70.0, 'fixed': True}),
                Command.create({'product_id': self.motor.id, 'uom_id': self.motor.uom_id.id,
                                'include': True, 'cost_share': 50.0, 'fixed': True}),
                Command.create({'product_id': self.suspension.id, 'uom_id': self.suspension.uom_id.id,
                                'include': True, 'cost_share': 0.0, 'fixed': False}),
            ],
        })
        with self.assertRaises(UserError):
            wiz.action_spread_rest()

    def test_gate_entry_qc_shows_in_tracking(self):
        """Goods booked at Gate Entry count as Received while QC is open; after QC
        the pass / reject figures are in kits (limiting part)."""
        gate = self.env.ref('elegomotors_setup.picking_type_gate_entry', raise_if_not_found=False)
        if not gate:
            self.skipTest('No Gate Entry operation type')
        self.chassis.product_tmpl_id.x_qc_required = True
        self.motor.product_tmpl_id.x_qc_required = True
        po = self._approved_confirmed_po(kits=10, price=1000.0)
        picking = self._grn(po, picking_type=gate)
        picking.action_confirm()
        po.invalidate_recordset()
        self.assertAlmostEqual(po.x_trk_received_qty, 10.0, msg='Booked at the gate = received')
        self.assertAlmostEqual(po.x_trk_pending_qty, 0.0)
        self.assertAlmostEqual(po.x_trk_qc_pending_qty, 10.0)
        self.assertEqual(po.x_trk_stage, 'quality')
        self.assertIn(picking.name, po.x_trk_qc_refs)
        # QC: 8 of 10 chassis pass, 9 of 10 motors pass
        for move in picking.move_ids:
            if move.product_id == self.chassis:
                move.x_qty_qc_passed = 8.0
            elif move.product_id == self.motor:
                move.x_qty_qc_passed = 9.0
        picking.action_gate_entry_approve_qc()
        po.invalidate_recordset()
        self.assertAlmostEqual(po.x_trk_qc_passed_qty, 8.0, msg='limited by the part with fewest passed')
        self.assertAlmostEqual(po.x_trk_qc_rejected_qty, 2.0)
        self.assertAlmostEqual(po.x_trk_qc_pending_qty, 0.0)
        self.assertEqual(po.x_trk_stage, 'partial_qc', 'Rejected parts wait for replacement')

    def _bike_with_bom(self):
        bike = self.env['product.template'].create({
            'name': 'ZZ Test Bike', 'type': 'consu', 'is_storable': True,
            'x_is_ego_bike': True, 'x_serial_prefix': 'ZZTB'})
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': bike.id, 'type': 'normal', 'product_qty': 1.0,
            'bom_line_ids': [
                Command.create({'product_id': self.chassis.id, 'product_qty': 1.0}),
                Command.create({'product_id': self.motor.id, 'product_qty': 1.0}),
                Command.create({'product_id': self.suspension.id, 'product_qty': 2.0}),
            ]})
        return bike, bom

    def test_kit_is_linked_to_its_bike_and_can_be_updated_from_it(self):
        bike, bike_bom = self._bike_with_bom()
        Wizard = self.env['elegomotors.ckd.kit.wizard']
        wiz = Wizard.create({'bike_tmpl_id': bike.id, 'kit_name': 'ZZ Test Bike CKD Kit'})
        wiz._reload_parts()
        shares = {self.chassis: 50.0, self.motor: 30.0, self.suspension: 20.0}
        for line in wiz.line_ids:
            line.cost_share = shares[line.product_id]
        wiz.action_create()
        kit = self.env['mrp.bom'].search([('x_ckd_bike_tmpl_id', '=', bike.id)])
        self.assertEqual(len(kit), 1, 'The new kit remembers which bike it is for')
        self.assertTrue(kit.x_is_ckd_kit)
        kit.action_approve_cost_share()
        self.assertTrue(kit.x_cost_share_approved)

        # a second kit for the same bike + colour is refused: update the existing one
        again = Wizard.create({'bike_tmpl_id': bike.id, 'kit_name': 'ZZ Test Bike CKD Kit 2'})
        again._reload_parts()
        with self.assertRaises(UserError):
            again.action_create()

        # the bike's BoM changes: suspension gone, motor x2, a new part
        extra = self.env['product.product'].create({
            'name': 'ZZ Test New Part', 'type': 'consu', 'is_storable': True,
            'categ_id': self.category.id})
        bike_bom.bom_line_ids.filtered(lambda l: l.product_id == self.suspension).unlink()
        bike_bom.bom_line_ids.filtered(lambda l: l.product_id == self.motor).product_qty = 2.0
        bike_bom.write({'bom_line_ids': [Command.create({'product_id': extra.id, 'product_qty': 1.0})]})

        upd = Wizard.create({'mode': 'update', 'kit_bom_id': kit.id, 'bike_tmpl_id': bike.id})
        upd._reload_for_update()
        status = {l.product_id: (l.status, l.include, l.cost_share) for l in upd.line_ids}
        self.assertEqual(status[self.chassis][0], 'same')
        self.assertEqual(status[self.motor][0], 'qty')
        self.assertEqual(status[self.suspension][:2], ('removed', False))
        self.assertEqual(status[extra][:2], ('new', True))
        self.assertAlmostEqual(status[extra][2], 20.0, msg='What is left of 100% goes to the new part')
        self.assertAlmostEqual(upd.total_share, 100.0)
        upd.action_create()
        parts = {l.product_id: (l.product_qty, l.cost_share) for l in kit.bom_line_ids}
        self.assertEqual(set(parts), {self.chassis, self.motor, extra})
        self.assertEqual(parts[self.motor][0], 2.0)
        self.assertAlmostEqual(parts[self.chassis][1], 50.0)
        self.assertAlmostEqual(parts[extra][1], 20.0)
        self.assertFalse(kit.x_cost_share_approved, 'A changed kit must be approved again')

    def test_update_button_opens_the_wizard_on_the_kit(self):
        bike, _bike_bom = self._bike_with_bom()
        self.bom.write({'x_ckd_bike_tmpl_id': bike.id})
        action = self.bom.action_update_from_bike()
        wiz = self.env['elegomotors.ckd.kit.wizard'].browse(action['res_id'])
        self.assertEqual(wiz.mode, 'update')
        self.assertEqual(wiz.kit_bom_id, self.bom)
        self.assertTrue(wiz.line_ids, 'The comparison with the bike BoM is already loaded')

    def test_bill_of_entry_defaults_do_not_break(self):
        res = self.env['elegomotors.bill.of.entry'].default_get(
            ['line_ids', 'igst_debit_account_id', 'igst_journal_id'])
        self.assertEqual(len(res['line_ids']), 8)

    def test_kit_wizard_leaves_out_battery_and_charger_but_not_wires(self):
        Wizard = self.env['elegomotors.ckd.kit.wizard']
        Product = self.env['product.product']
        names = {
            'ZZ Battery Pack \u2014 Lead Acid 60V32Ah': True,
            'ZZ Battery Cell \u2014 Lead 12V32AH': True,
            'ZZ Lead charger 60v4amp': True,
            'ZZ BATTERY CONNECTION BIG WIRE': False,
            'ZZ 1.1/1.2 BATTERT CLAMP': False,
        }
        for name, separate in names.items():
            product = Product.create({'name': name, 'type': 'consu'})
            self.assertEqual(Wizard._is_separate_part(product), separate, name)
        # any other part can be marked "bought separately" by hand, no code needed
        odd = Product.create({'name': 'ZZ BAT-60-30 (new battery type)', 'type': 'consu'})
        self.assertFalse(Wizard._is_separate_part(odd))
        odd.product_tmpl_id.x_ckd_separate_line = True
        self.assertTrue(Wizard._is_separate_part(odd))

    def test_production_scan_knows_a_colour_added_later(self):
        Scan = self.env['elegomotors.global.scan.wizard']
        self.assertEqual(Scan._resolve_color_code('grey'), 'Gray', 'printed-label aliases still work')
        self.assertIsNone(Scan._resolve_color_code('Chartreuse'))
        attr = self.env.ref('elegomotors_setup.attr_ego_color')
        self.env['product.attribute.value'].create({'attribute_id': attr.id, 'name': 'Chartreuse'})
        self.assertEqual(Scan._resolve_color_code('CHARTREUSE'), 'Chartreuse')
        self.assertIn('CHARTREUSE', Scan._valid_color_codes_text())

    def test_new_bike_model_and_its_ckd_kit_need_no_developer(self):
        """A brand-new model with brand-new colours, made only through the wizards:
        New Bike Model (with a part list) -> New CKD Kit -> approve -> on a PO."""
        import base64
        csv_text = (
            'Component Name,Quantity,Colour\n'
            'ZZ DYN CHASSIS,1,\n'
            'ZZ DYN MOTOR,1,\n'
            'ZZ DYN WIRE,2,\n'
            'ZZ DYN PANEL TEALX,1,TealX\n'
            'ZZ DYN PANEL MAGENTAX,1,MagentaX\n'
        )
        model_wiz = self.env['elegomotors.new.bike.model.wizard'].create({
            'mode': 'new_model', 'name': 'ZZ Dynamic Bike 9.9', 'x_serial_prefix': 'ZZDYN99',
            'colour_names': 'TealX, MagentaX',
            'bom_file': base64.b64encode(csv_text.encode()), 'bom_filename': 'bom.csv',
        })
        model_wiz.action_check()
        model_wiz.new_part_categ_id = self.category          # Average costing
        model_wiz.line_ids.filtered(
            lambda l: not l.product_tmpl_id and not l.create_new).write({'create_new': True})
        model_wiz.action_create()
        bike = self.env['product.template'].search([('name', '=', 'ZZ Dynamic Bike 9.9')])
        self.assertTrue(bike.x_is_ego_bike, 'The new model is a bike model')
        new_part = self.env['product.product'].search([('name', '=', 'ZZ DYN CHASSIS')])
        self.assertEqual(new_part.categ_id, self.category, 'New parts go to the chosen category')
        self.assertEqual(new_part.cost_method, 'average')

        teal = bike.attribute_line_ids.value_ids.filtered(lambda v: v.name == 'TealX')
        kit_wiz = self.env['elegomotors.ckd.kit.wizard'].create({
            'bike_tmpl_id': bike.id, 'colour_value_id': teal.id})
        kit_wiz._reload_parts()
        self.assertEqual(kit_wiz.kit_name, 'ZZ Dynamic Bike 9.9 CKD Kit \u2013 TealX')
        parts = kit_wiz.line_ids.mapped('product_id.name')
        self.assertEqual(sorted(parts), ['ZZ DYN CHASSIS', 'ZZ DYN MOTOR', 'ZZ DYN PANEL TEALX', 'ZZ DYN WIRE'],
                         'Common parts plus the Teal-only panel, and not the Magenta panel')
        # type the shares we know, spread the rest, create, approve
        for line in kit_wiz.line_ids:
            if line.product_id.name == 'ZZ DYN CHASSIS':
                line.write({'cost_share': 40.0, 'fixed': True})
        kit_wiz.action_spread_rest()
        self.assertAlmostEqual(kit_wiz.total_share, 100.0)
        kit_wiz.action_create()
        kit = self.env['mrp.bom'].search([('x_ckd_bike_tmpl_id', '=', bike.id), ('x_ckd_colour_id', '=', teal.id)])
        self.assertEqual(len(kit), 1)
        kit.action_approve_cost_share()
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [Command.create({
                'product_id': kit.product_tmpl_id.product_variant_id.id, 'product_qty': 5,
                'price_unit': 1000.0, 'name': kit.product_tmpl_id.name})],
        })
        po.button_confirm()
        self.assertEqual(po.state, 'purchase')
        self.assertTrue(po.order_line._ckd_allocation())
        # receive it: every part is valued from the PO price (not 0), 5 kits x 1000
        picking = self._grn(po)
        self._receive(picking)
        layers = self.env['stock.valuation.layer'].search([('stock_move_id', 'in', picking.move_ids.ids)])
        self.assertAlmostEqual(sum(layers.mapped('value')), 5000.0, places=2)
        # the other colour has its own kit, no clash
        magenta = bike.attribute_line_ids.value_ids.filtered(lambda v: v.name == 'MagentaX')
        other = self.env['elegomotors.ckd.kit.wizard'].create({
            'bike_tmpl_id': bike.id, 'colour_value_id': magenta.id})
        other._reload_parts()
        self.assertIn('ZZ DYN PANEL MAGENTAX', other.line_ids.mapped('product_id.name'))
        # the model's colours scan in the production wizard too
        self.assertEqual(
            self.env['elegomotors.global.scan.wizard']._resolve_color_code('tealx'), 'TealX')

    def test_bill_of_entry_needs_receipts_and_amounts(self):
        boe = self.env['elegomotors.bill.of.entry'].create({'boe_number': 'TEST-BOE-2'})
        with self.assertRaises(UserError):
            boe.action_create_landed_cost()
