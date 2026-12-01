# -*- coding: utf-8 -*-
"""CKD GRN merge display: a part shared by several CKD kits must show as
ONE row in the Operations tab — in every state (Draft, after Mark as Todo,
in QC, Done) — with Demand/Quantity/Received/QC Passed/QC Failed/Final each
summed across every kit sharing the part, the Kit column listing every kit,
and cancelled or duplicate kit moves never their own row or counted twice.

The old mechanism only hid the duplicate rows with CSS (decoration-muted +
display:none) while every move, hidden or cancelled, stayed in the x2many
Odoo's list widget and pager actually count — a receipt with many shared
parts showed blank pages past the point where a page was mostly hidden
duplicates (EGO/GRN/00251: 216 moves for 122 parts). This suite exercises
the real fix: StockMove.x_ckd_merge_exclude (stored) flags every row that
must not appear, ANDed into move_ids_without_package's own field domain
(the field that actually restricts what the Operations list and its pager
ever load — a view-level domain attribute does not) — so the pager, page
count and totals are all correct, not just the on-screen appearance.

A move must only ever be excluded once it is a REAL, already-created
stock.move: the GRN picker's "New Receipt" screen builds the records it
is about to create from this exact same field, before the receipt is
even saved (see _grn() below) — excluding a part's second kit there,
before its own move exists at all, silently drops that kit's share
rather than merely hiding it. _compute_ckd_merge_display skips any
move whose id is still a NewId (not yet persisted) for exactly this
reason; test_shared_part_with_tied_kit_quantities_still_creates_both_
real_moves below is the regression this guards.

Reuses TestCkdFlow's setUpClass (kit, chassis/motor/suspension, vendor) and
helpers (_grn, _receive, _moves_of, _two_kits_sharing_the_chassis, ...)."""
from odoo import Command

from .test_ckd_flow import TestCkdFlow


class TestCkdMergeDisplay(TestCkdFlow):

    # ---------------------------------------------------------- one row

    def test_shared_part_is_one_row_in_draft_and_after_confirm(self):
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        rows = picking.move_ids_without_package.filtered(lambda m: m.product_id == self.chassis)
        self.assertEqual(len(rows), 1, 'one row for the shared chassis, in Draft')
        real_moves = picking.move_ids.filtered(lambda m: m.product_id == self.chassis)
        self.assertEqual(len(real_moves), 2, 'two real moves still exist underneath, one per kit')

        picking.action_confirm()  # "Mark as Todo"
        rows = picking.move_ids_without_package.filtered(lambda m: m.product_id == self.chassis)
        self.assertEqual(len(rows), 1, 'still one row after Mark as Todo')

    def test_shared_part_with_tied_kit_quantities_still_creates_both_real_moves(self):
        """Regression: when both kit lines order the SAME quantity (a tie
        in the GRN picker's candidate-picking "room" calculation), the real
        move for the second kit must still exist in the database — not be
        silently dropped before it is ever created. The GRN picker builds
        its create() vals straight from move_ids_without_package (see
        _grn() above, which mirrors the real "New Receipt" screen), so if
        that field's own filtering ran on the in-memory, not-yet-saved
        onchange records, the non-representative kit's part would never be
        created at all — merged into nothing, not merely hidden."""
        kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=1, kits_b=1)
        picking = self._grn(po)
        chassis_moves = self._moves_of(picking, self.chassis)
        self.assertEqual(len(chassis_moves), 2, "both kits' own chassis move must be created, not just one")
        self.assertEqual(set(chassis_moves.mapped('purchase_line_id.product_id')), {self.kit, kit_b})
        rows = picking.move_ids_without_package.filtered(lambda m: m.product_id == self.chassis)
        self.assertEqual(len(rows), 1, 'still one merged row for display')
        self.assertAlmostEqual(rows.x_ckd_merge_total_demand, 2.0)

    def test_three_kits_sharing_a_part_is_still_one_row(self):
        lamp = self._part('ZZ Test Lamp')
        kit_b = self._kit('ZZ Test CKD Kit Blue', [(self.chassis, 1.0, 60.0), (lamp, 2.0, 40.0)])
        kit_c = self._kit('ZZ Test CKD Kit Green', [(self.chassis, 2.0, 70.0), (lamp, 1.0, 30.0)])
        po = self._po_of([(self.kit, 5), (kit_b, 5), (kit_c, 2)])
        picking = self._grn(po)
        picking.action_confirm()
        rows = picking.move_ids_without_package.filtered(lambda m: m.product_id == self.chassis)
        self.assertEqual(len(rows), 1)
        self.assertIn(self.kit.name, rows.x_ckd_merge_used_in)
        self.assertIn(kit_b.name, rows.x_ckd_merge_used_in)
        self.assertIn(kit_c.name, rows.x_ckd_merge_used_in)

    def test_row_count_equals_unique_products_among_live_moves(self):
        """The pager's row count — not hardcoded, derived from the data."""
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        picking.action_confirm()
        live_products = picking.move_ids.filtered(lambda m: m.state != 'cancel').mapped('product_id')
        expected = len(set(live_products.ids))
        self.assertEqual(len(picking.move_ids_without_package), expected)
        self.assertFalse(any(picking.move_ids_without_package.mapped('x_ckd_merge_exclude')),
                          'no row in the list is itself flagged excluded')

    def test_no_excluded_or_cancelled_row_ever_shows(self):
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        picking.action_confirm()
        for row in picking.move_ids_without_package:
            self.assertNotEqual(row.state, 'cancel')
            self.assertFalse(row.x_ckd_merge_exclude)

    # ------------------------------------------------- cancelled moves

    def test_cancelled_ckd_component_from_a_short_receipt_is_not_a_row(self):
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        self._receive(picking, {self.chassis: 2.0}, cancel_remainder=True)
        picking.invalidate_recordset()
        cancelled = picking.move_ids.filtered(lambda m: m.state == 'cancel')
        self.assertTrue(cancelled, 'the short remainder really was cancelled')
        self.assertNotIn(self.chassis, picking.move_ids_without_package.mapped('product_id'),
                          'nothing of the chassis is left to show on this receipt any more')

    def test_second_grn_completing_a_line_cancels_the_stale_draft_rows(self):
        """Mirrors the client's bug report: a first GRN left in Draft, a
        second GRN for the same PO fully receives and validates it —
        completing both PO lines auto-cancels the matching untouched moves
        on the first (still draft) receipt (StockPicking.
        _ego_close_completed_po_leftovers). Those cancelled CKD-kit moves
        must not be rows on the draft receipt any more."""
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        first = self._grn(po)  # left untouched in draft

        second = self._grn(po)
        self._receive(second)  # fully receives everything: completes both PO lines

        first.invalidate_recordset()
        cancelled_chassis = first.move_ids.filtered(
            lambda m: m.product_id == self.chassis and m.state == 'cancel')
        self.assertEqual(len(cancelled_chassis), 2, "both kits' stale chassis moves were auto-cancelled")
        self.assertNotIn(
            self.chassis, first.move_ids_without_package.mapped('product_id'),
            'the auto-cancelled CKD part must not be a row on the stale draft receipt')

    # --------------------------------------------------- totals summed

    def test_every_merged_total_equals_the_sum_of_non_cancelled_moves(self):
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        move_a, move_b = self._moves_of(picking, self.chassis)
        move_a.x_ckd_merge_received_input = 7.0
        move_a.x_ckd_merge_qc_passed_input = 5.0
        move_a.quantity = move_a.x_qty_received
        move_b.quantity = move_b.x_qty_received
        picking.x_gate_entry_state = 'ready'

        rep = move_a._ckd_merge_representative()
        group = move_a._ckd_merge_group()
        self.assertEqual(rep, move_a, 'kit A (first in line) is the representative')
        self.assertAlmostEqual(rep.x_ckd_merge_total_demand, sum(group.mapped('product_uom_qty')))
        self.assertAlmostEqual(rep.x_ckd_merge_received_input, sum(group.mapped('x_qty_received')))
        self.assertAlmostEqual(rep.x_ckd_merge_qc_passed_input, sum(group.mapped('x_qty_qc_passed')))
        self.assertAlmostEqual(rep.x_ckd_merge_quantity, sum(group.mapped('quantity')),
                                msg='Quantity ("Done") is summed too, not just Demand/Received/QC Passed')
        self.assertAlmostEqual(
            rep.x_qty_qc_failed, sum(group.mapped('x_qty_received')) - sum(group.mapped('x_qty_qc_passed')))
        self.assertAlmostEqual(rep.x_qty_final, sum(group.mapped('x_qty_qc_passed')))

    def test_ckd_merge_quantity_distributes_like_received(self):
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        move_a, move_b = self._moves_of(picking, self.chassis)  # demand 3 / 4, x_qty_received 3 / 4

        move_a.quantity = 2.0
        move_b.quantity = 3.0
        self.assertAlmostEqual(move_a.x_ckd_merge_quantity, 5.0, msg='combined total on the representative row')

        move_a.x_ckd_merge_quantity = 6.0  # kit A takes its own Received (3) first, kit B gets the remaining 3
        self.assertAlmostEqual(move_a.quantity, 3.0)
        self.assertAlmostEqual(move_b.quantity, 3.0, msg='capped at Received too (4), but only 3 is left to give')

    # ------------------------------------------------------- deletion

    def test_deleting_a_merged_row_removes_every_kit_move_for_that_part(self):
        _kit_b, _lamp, po = self._two_kits_sharing_the_chassis(kits_a=3, kits_b=4)
        picking = self._grn(po)
        move_a, move_b = self._moves_of(picking, self.chassis)
        self.assertEqual(move_a._ckd_merge_representative(), move_a)

        move_a.unlink()
        self.assertFalse(move_b.exists(),
                          "kit B's own move must go together with the representative, not be left orphaned")

    def test_deleting_an_unshared_part_only_removes_itself(self):
        po = self._approved_confirmed_po(kits=10)
        picking = self._grn(po)
        motor_move = self._moves_of(picking, self.motor)
        chassis_move = self._moves_of(picking, self.chassis)

        motor_move.unlink()
        self.assertTrue(chassis_move.exists(), 'an unrelated part is not touched')

    # ------------------------------------------- battery/charger unaffected

    def test_battery_and_charger_style_lines_are_unaffected(self):
        battery = self._part('ZZ Test Battery Cell')
        self.bom.action_approve_cost_share()
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [
                Command.create({'product_id': self.kit.id, 'product_qty': 5,
                                'price_unit': 1000.0, 'name': self.kit.name}),
                Command.create({'product_id': battery.id, 'product_qty': 50,
                                'price_unit': 10.0, 'name': battery.name}),
            ],
        })
        po.button_confirm()
        picking = self._grn(po)
        battery_move = self._moves_of(picking, battery)

        self.assertEqual(len(battery_move), 1)
        self.assertFalse(battery_move.bom_line_id, 'not exploded from any kit BoM')
        self.assertFalse(battery_move.x_ckd_merge_exclude)
        self.assertIn(battery, picking.move_ids_without_package.mapped('product_id'))
