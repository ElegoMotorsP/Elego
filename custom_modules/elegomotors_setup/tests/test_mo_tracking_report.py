# -*- coding: utf-8 -*-
"""MO Tracking report: the stage/pending-qty compute logic, the issue/FG
picking references, and the Excel download.

Mirrors test_po_tracking_report.py's style: drive the report's own stored
fields and reference lookups directly off plain data (ordinary writes, plain
pickings), the same way that file manipulates x_gate_entry_state by hand
rather than driving the full Store/QC UI flow. button_mark_done()'s own
state-machine guards (serial scanning, Issue-to-Production, QC gating) are
mrp_production.py's concern and already exercised by hand on Odoo.sh per the
project's own CKD testing notes - this file only has to prove _compute_x_trk_*
reacts correctly to the fields it depends on.
"""
import base64
import io
import zipfile

from odoo import Command
from odoo.tests.common import TransactionCase, tagged

from ..models.bom_sheet_utils import read_table


@tagged('post_install', '-at_install')
class TestMoTrackingReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.raw = env['product.product'].create({
            'name': 'ZZ Test MO Raw Material', 'type': 'consu', 'is_storable': True,
        })
        cls.fg = env['product.product'].create({
            'name': 'ZZ Test MO Finished Good', 'type': 'consu', 'is_storable': True,
        })
        cls.bom = env['mrp.bom'].create({
            'product_tmpl_id': cls.fg.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'normal',
            'bom_line_ids': [Command.create({'product_id': cls.raw.id, 'product_qty': 1.0})],
        })

    def _mo(self, qty=10):
        return self.env['mrp.production'].create({
            'product_id': self.fg.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
        })

    def test_stage_through_the_lifecycle(self):
        mo = self._mo(10)
        self.assertEqual(mo.x_trk_stage, 'draft')
        self.assertAlmostEqual(mo.x_trk_pending_qty, 10.0)

        mo.action_confirm()
        self.assertEqual(mo.x_trk_stage, 'confirmed', 'confirmed, nothing produced yet')
        self.assertAlmostEqual(mo.x_trk_pending_qty, 10.0)

        mo.write({'qty_producing': 4.0})
        self.assertEqual(mo.x_trk_stage, 'in_progress')

        mo.write({'qty_producing': 0.0, 'qty_produced': 4.0})
        self.assertAlmostEqual(mo.x_trk_pending_qty, 6.0, msg='4 of 10 produced')
        self.assertEqual(mo.x_trk_stage, 'in_progress', 'already produced some, still mid-batch')

        mo.write({'state': 'done', 'qty_produced': 10.0})
        self.assertEqual(mo.x_trk_stage, 'qc_pending', 'done but QC not yet recorded')
        self.assertAlmostEqual(mo.x_trk_pending_qty, 0.0)

        mo.write({'qc_state': 'failed'})
        self.assertEqual(mo.x_trk_stage, 'qc_failed')

        mo.write({'qc_state': 'passed'})
        self.assertEqual(mo.x_trk_stage, 'completed')

    def test_cancelled_mo_has_zero_pending(self):
        mo = self._mo(5)
        mo.action_confirm()
        mo.action_cancel()
        self.assertEqual(mo.x_trk_stage, 'cancelled')
        self.assertAlmostEqual(mo.x_trk_pending_qty, 0.0, msg='nothing pending once cancelled')

    def test_fg_ref_picks_up_the_finished_goods_transfer(self):
        mo = self._mo(3)
        mo.action_confirm()
        self.assertEqual(mo.x_trk_fg_ref, '', 'no FG transfer yet')

        fg_type = self.env.ref('elegomotors_setup.picking_type_fg_to_stock')
        picking = self.env['stock.picking'].create({
            'picking_type_id': fg_type.id,
            'origin': mo.name,
            'location_id': fg_type.default_location_src_id.id,
            'location_dest_id': fg_type.default_location_dest_id.id,
        })
        mo.invalidate_recordset()
        self.assertIn(picking.name, mo.x_trk_fg_ref)

    def test_issue_ref_picks_up_the_production_issue_picking(self):
        mo = self._mo(3)
        mo.action_confirm()
        issue_type = self.env.ref('elegomotors_setup.picking_type_production_issue')
        mo.x_consolidated_picking_id = self.env['stock.picking'].create({
            'picking_type_id': issue_type.id,
            'location_id': issue_type.default_location_src_id.id,
            'location_dest_id': issue_type.default_location_dest_id.id,
        })
        mo.invalidate_recordset()
        self.assertIn(mo.x_consolidated_picking_id.name, mo.x_trk_issue_ref)

    def test_excel_download_has_the_report_columns(self):
        mo = self._mo(2)
        wizard = self.env['elegomotors.mo.tracking.export'].create(
            {'production_ids': [Command.set(mo.ids)]})
        action = wizard.action_download()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        attachment = self.env['ir.attachment'].browse(
            int(action['url'].split('/web/content/')[1].split('?')[0]))
        book = zipfile.ZipFile(io.BytesIO(base64.b64decode(attachment.datas)))
        text = book.read('xl/sharedStrings.xml').decode()
        for expected in ('MO No.', 'Qty To Produce', 'Current Stage', mo.name):
            self.assertIn(expected, text)

    def test_sr_no_is_first_column_and_sequential(self):
        mo1 = self._mo(2)
        mo2 = self._mo(3)
        wizard = self.env['elegomotors.mo.tracking.export'].create(
            {'production_ids': [Command.set((mo1 | mo2).ids)]})
        content = base64.b64decode(self.env['ir.attachment'].browse(
            int(wizard.action_download()['url'].split('/web/content/')[1].split('?')[0])).datas)
        grid = read_table(content)
        header = grid[0]
        self.assertEqual(header[0], 'Sr. No.')
        self.assertEqual(header[1], 'MO No.', 'every other column just shifted right by one')
        data_rows = [r for r in grid[1:] if r]
        self.assertEqual(len(data_rows), 2)
        self.assertEqual([r[0] for r in data_rows], [1.0, 2.0])
