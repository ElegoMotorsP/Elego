# -*- coding: utf-8 -*-
"""Excel download of the MO Tracking report.

Same idea as PO Tracking's / SO Tracking's export (po_tracking_export.py,
so_tracking_export.py): the sheet is built straight from the report's own
fields (the stored x_trk_* fields plus the standard product_qty /
qty_produced Odoo already computes), so the Excel can never disagree with
the screen.
"""
import base64
import io
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError

from .mo_tracking import MO_TRACKING_STAGES

try:
    import xlsxwriter
except ImportError:  # pragma: no cover - xlsxwriter ships with Odoo
    xlsxwriter = None

# (heading, width) in display order
COLUMNS = [
    ('Sr. No.', 7), ('MO No.', 16), ('Product', 28), ('Colour', 12), ('BoM', 20), ('Batch Reference', 18),
    ('Qty To Produce', 13), ('Produced', 11), ('Pending', 11), ('Finished Serial No.', 20),
    ('Issue to Production No.', 24), ('QC Status', 12), ('FG Transfer No.', 20),
    ('MO State', 16), ('Current Stage', 24),
]
NUM = '#,##0.00'


class MoTrackingExport(models.TransientModel):
    _name = 'elegomotors.mo.tracking.export'
    _description = 'MO Tracking: download the Excel'

    production_ids = fields.Many2many(
        'mrp.production', string='Manufacturing Orders',
        help='The MOs ticked in the report. Leave empty to use the filters below.')
    production_count = fields.Integer(compute='_compute_production_count')
    date_from = fields.Date(string='Created From')
    date_to = fields.Date(string='Created To')
    product_id = fields.Many2one('product.product', string='Product')
    stage = fields.Selection(MO_TRACKING_STAGES, string='Stage')
    include_cancelled = fields.Boolean(string='Include cancelled MOs', default=True)

    @api.depends('production_ids')
    def _compute_production_count(self):
        for wiz in self:
            wiz.production_count = len(wiz.production_ids)

    def _productions(self):
        self.ensure_one()
        if self.production_ids:
            productions = self.production_ids
        else:
            domain = []
            if self.date_from:
                domain.append(('create_date', '>=', fields.Datetime.to_datetime(self.date_from)))
            if self.date_to:
                domain.append(('create_date', '<', fields.Datetime.to_datetime(self.date_to) + timedelta(days=1)))
            if self.product_id:
                domain.append(('product_id', '=', self.product_id.id))
            if self.stage:
                domain.append(('x_trk_stage', '=', self.stage))
            productions = self.env['mrp.production'].search(domain)
        if not self.include_cancelled:
            productions = productions.filtered(lambda p: p.state != 'cancel')
        return productions.sorted('name', reverse=True)

    def _build_xlsx(self, productions):
        if xlsxwriter is None:
            raise UserError('The Excel library (xlsxwriter) is not installed on this server.')
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = book.add_worksheet('MO Tracking')
        head = book.add_format({
            'bold': True, 'bg_color': '#714B67', 'font_color': '#FFFFFF', 'border': 1,
            'text_wrap': True, 'valign': 'vcenter'})
        cell_text = book.add_format({'border': 1})
        cell_num = book.add_format({'border': 1, 'num_format': NUM})

        for col, (title, width) in enumerate(COLUMNS):
            sheet.write(0, col, title, head)
            sheet.set_column(col, col, width)
        sheet.set_row(0, 30)
        sheet.freeze_panes(1, 1)

        state_labels = dict(productions._fields['state']._description_selection(self.env))
        qc_labels = dict(productions._fields['qc_state']._description_selection(self.env))
        stage_labels = dict(productions._fields['x_trk_stage']._description_selection(self.env))

        for row, prod in enumerate(productions, start=1):
            sheet.write(row, 0, row, cell_text)
            sheet.write(row, 1, prod.name, cell_text)
            sheet.write(row, 2, prod.product_id.display_name or '', cell_text)
            sheet.write(row, 3, prod.x_color or '', cell_text)
            sheet.write(row, 4, prod.bom_id.display_name or '', cell_text)
            sheet.write(row, 5, prod.x_batch_mo_ref or '', cell_text)
            sheet.write_number(row, 6, prod.product_qty, cell_num)
            sheet.write_number(row, 7, prod.qty_produced, cell_num)
            sheet.write_number(row, 8, prod.x_trk_pending_qty, cell_num)
            sheet.write(row, 9, prod.x_finished_serial or '', cell_text)
            sheet.write(row, 10, prod.x_trk_issue_ref or '', cell_text)
            sheet.write(row, 11, qc_labels.get(prod.qc_state, ''), cell_text)
            sheet.write(row, 12, prod.x_trk_fg_ref or '', cell_text)
            sheet.write(row, 13, state_labels.get(prod.state, ''), cell_text)
            sheet.write(row, 14, stage_labels.get(prod.x_trk_stage, ''), cell_text)
        book.close()
        return output.getvalue()

    def action_download(self):
        self.ensure_one()
        productions = self._productions()
        if not productions:
            raise UserError('No manufacturing orders match: change the filters, or untick fewer of them.')
        content = self._build_xlsx(productions)
        attachment = self.env['ir.attachment'].create({
            'name': 'MO_Tracking_%s.xlsx' % fields.Date.context_today(self),
            'type': 'binary',
            'datas': base64.b64encode(content),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        })
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % attachment.id,
            'target': 'self',
        }
