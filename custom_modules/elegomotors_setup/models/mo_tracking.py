# -*- coding: utf-8 -*-
"""All Manufacturing Order Tracking Report.

One row per Manufacturing Order: qty to produce vs produced vs pending,
the post-production QC status, the material-issue / finished-goods picking
references, and the MO's current stage from Draft through to Completed.
Cancelled MOs stay in the list, same convention as PO Tracking
(po_tracking.py) and SO Tracking (so_tracking.py).

Everything the report shows is stored on the MO itself (or built on demand
from its own pickings), so the standard list filters, grouping and the
native Export work on it. The list itself is views/mo_tracking_views.xml.
"""
from collections import defaultdict

from odoo import api, fields, models

MO_TRACKING_STAGES = [
    ('draft', 'Draft'),
    ('confirmed', 'Confirmed - Not Started'),
    ('in_progress', 'In Progress'),
    ('qc_pending', 'Produced - QC Pending'),
    ('qc_failed', 'QC Failed - Rework'),
    ('completed', 'Completed'),
    ('cancelled', 'Cancelled'),
]


class MrpProductionTracking(models.Model):
    _inherit = 'mrp.production'

    x_trk_pending_qty = fields.Float(
        string='Pending', compute='_compute_x_trk_pending_qty', store=True,
        digits='Product Unit of Measure',
        help='Qty to Produce - Produced (0 for a cancelled MO).')
    x_trk_stage = fields.Selection(
        MO_TRACKING_STAGES, string='Current Stage',
        compute='_compute_x_trk_stage', store=True, index=True)

    x_trk_issue_ref = fields.Char(
        string='Issue to Production No.', compute='_compute_x_trk_refs',
        help="The picking(s) that issued this MO's components to Production.")
    x_trk_fg_ref = fields.Char(
        string='FG Transfer No.', compute='_compute_x_trk_refs',
        help="The picking(s) that moved this MO's finished goods to the Finished Goods Store.")

    @api.depends('product_qty', 'qty_produced', 'state')
    def _compute_x_trk_pending_qty(self):
        for prod in self:
            prod.x_trk_pending_qty = (
                0.0 if prod.state == 'cancel' else max(prod.product_qty - prod.qty_produced, 0.0)
            )

    @api.depends('state', 'qc_state', 'qty_producing', 'qty_produced')
    def _compute_x_trk_stage(self):
        for prod in self:
            if prod.state == 'cancel':
                prod.x_trk_stage = 'cancelled'
            elif prod.state == 'draft':
                prod.x_trk_stage = 'draft'
            elif prod.state == 'done':
                if prod.qc_state == 'passed':
                    prod.x_trk_stage = 'completed'
                elif prod.qc_state == 'failed':
                    prod.x_trk_stage = 'qc_failed'
                else:
                    prod.x_trk_stage = 'qc_pending'
            elif prod.qty_producing or prod.qty_produced:
                prod.x_trk_stage = 'in_progress'
            else:
                prod.x_trk_stage = 'confirmed'

    def _trk_fg_picking_type(self):
        return self.env.ref('elegomotors_setup.picking_type_fg_to_stock', raise_if_not_found=False)

    def _trk_issue_picking_type(self):
        return self.env.ref('elegomotors_setup.picking_type_production_issue', raise_if_not_found=False)

    @api.depends('name', 'picking_ids', 'picking_ids.name', 'picking_ids.state', 'x_consolidated_picking_id')
    def _compute_x_trk_refs(self):
        fg_type = self._trk_fg_picking_type()
        issue_type = self._trk_issue_picking_type()
        by_origin = defaultdict(lambda: self.env['stock.picking'])
        if fg_type:
            names = [n for n in self.mapped('name') if n]
            for picking in self.env['stock.picking'].search(
                [('picking_type_id', '=', fg_type.id), ('origin', 'in', names)]
            ):
                by_origin[picking.origin] |= picking
        for prod in self:
            issue_pickings = prod.x_consolidated_picking_id
            if issue_type:
                issue_pickings |= prod.picking_ids.filtered(
                    lambda p: p.picking_type_id == issue_type and p.state != 'cancel'
                )
            prod.x_trk_issue_ref = ', '.join(dict.fromkeys(issue_pickings.mapped('name')))
            prod.x_trk_fg_ref = ', '.join(by_origin[prod.name].mapped('name'))

    def action_open_mo_tracking_export(self):
        """The "Download Excel" button of the report: opens the download window,
        for the MOs ticked in the list (or, with none ticked, for the filters
        of the window it opens)."""
        return {
            'type': 'ir.actions.act_window',
            'name': 'Download MO Tracking (Excel)',
            'res_model': 'elegomotors.mo.tracking.export',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_production_ids': [(6, 0, self.ids)]},
        }
