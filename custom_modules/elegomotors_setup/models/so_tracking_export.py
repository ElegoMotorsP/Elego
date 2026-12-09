# -*- coding: utf-8 -*-
"""Client Excel of the SO Tracking report.

Same layout as PO Tracking's export (po_tracking_export.py): one shaded row
per Sales Order (the order's own x_trk_* roll-up fields, as on screen), then
one row per Sales Order line under it (the line's x_trk_* fields plus the
standard qty_delivered / qty_invoiced / qty_to_invoice / invoice_status /
price_* Odoo already computes) — so the Excel can never disagree with the
screen, and each order's columns are written once instead of on every line.
"""
import base64
import io
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError

from .so_tracking import SO_TRACKING_STAGES

try:
    import xlsxwriter
except ImportError:  # pragma: no cover - xlsxwriter ships with Odoo
    xlsxwriter = None

# (heading, width) in the client's column order
COLUMNS = [
    ('Sr. No.', 7), ('Quotation No.', 16), ('Quotation Date', 16), ('Quotation Status', 16),
    ('Customer', 24), ('Salesperson', 16), ('Approval Status', 14), ('SO No.', 16), ('SO Date', 16),
    ('Approved By', 20), ('Approval Date', 16), ('Customer PO Ref.', 18), ('Product Code', 14),
    ('Product Name', 28), ('Model', 16), ('Colour', 12), ('UoM', 8), ('Ordered Qty', 11),
    ('Delivered Qty', 11), ('Return Qty', 10), ('Net Delivered Qty', 14), ('Pending Dispatch Qty', 14),
    ('DO / Out Order No.', 22), ('Dispatch Date', 16), ('Delivery Status', 12), ('Invoice No. / Date', 26),
    ('Invoiced Qty', 11), ('Pending Invoice Qty', 14), ('Unit Price', 11), ('Taxable Amount', 13),
    ('GST Amount', 11), ('Invoice Total', 13), ('Invoice Status', 12), ('Current Stage', 24),
]
NUM = '#,##0.00'
DATE = 'dd/mm/yyyy'


def _row_kind(line):
    """How this Sales Order line should read in the Excel: 'scooter' (the
    bike itself — the primary row a battery/charger is handed over with),
    'combo_child' (a battery/charger added alongside a bike by "Add Bike
    Combo", x_is_combo_item=True — shown indented under that bike), or
    'normal' (anything else, including a battery/charger sold on its own —
    never grouped just because of its name or category).

    Both signals are the SAME ones the quotation PDF (report_saleorder.xml)
    and tax invoice PDF (report_invoice.xml) already use to fold a combo
    accessory under its bike, and _combo_accessory_moves() in
    stock_picking.py uses to ship it with the right delivery: x_is_ego_bike
    on the product template (is this product a scooter at all) and
    x_is_combo_item on the line (was this added by the combo wizard, right
    after its own bike line, rather than sold standalone). A line is never
    both, so order doesn't matter here — but x_is_combo_item is checked
    first since that's the rarer, more specific signal.
    """
    if line.x_is_combo_item:
        return 'combo_child'
    if line.product_id.product_tmpl_id.x_is_ego_bike:
        return 'scooter'
    return 'normal'


class SoTrackingExport(models.TransientModel):
    _name = 'elegomotors.so.tracking.export'
    _description = 'SO Tracking: download the client Excel'

    order_ids = fields.Many2many(
        'sale.order', string='Sales Orders',
        help='The orders ticked in the report. Leave empty to use the filters below.')
    order_count = fields.Integer(compute='_compute_order_count')
    date_from = fields.Date(string='Order Date from')
    date_to = fields.Date(string='Order Date to')
    partner_id = fields.Many2one('res.partner', string='Customer')
    x_salesperson = fields.Selection([
        ('priyanka_kul', 'Priyanka Kul'),
        ('priyanka_sutar', 'Priyanka Sutar'),
        ('srushti_gund', 'Srushti Gund'),
    ], string='Salesperson')
    stage = fields.Selection(SO_TRACKING_STAGES, string='Stage')
    include_cancelled = fields.Boolean(string='Include cancelled orders', default=True)
    include_lines = fields.Boolean(
        string='Show the products under each order', default=True,
        help='One row per product line under each order row. Untick for one row per order only.')

    @api.depends('order_ids')
    def _compute_order_count(self):
        for wiz in self:
            wiz.order_count = len(wiz.order_ids)

    def _orders(self):
        self.ensure_one()
        if self.order_ids:
            orders = self.order_ids
        else:
            domain = []
            if self.date_from:
                domain.append(('date_order', '>=', fields.Datetime.to_datetime(self.date_from)))
            if self.date_to:
                domain.append(('date_order', '<', fields.Datetime.to_datetime(self.date_to) + timedelta(days=1)))
            if self.partner_id:
                domain.append(('partner_id', '=', self.partner_id.id))
            if self.x_salesperson:
                domain.append(('x_actual_salesperson', '=', self.x_salesperson))
            if self.stage:
                domain.append(('x_trk_stage', '=', self.stage))
            orders = self.env['sale.order'].search(domain)
        if not self.include_cancelled:
            orders = orders.filtered(lambda o: o.state != 'cancel')
        return orders.sorted('name', reverse=True)

    @staticmethod
    def _order_lines(order):
        # (sequence, id), not just id: a combo's battery/charger lines are
        # created immediately after their own bike line (combo_price.py's
        # action_add_combo), so creation order already keeps each group
        # together — sequence is the tie-break that still honours it if
        # someone later drags rows to reorder the Sales Order, which plain
        # id order wouldn't. This keeps a bike and its own battery/charger
        # adjacent under the order row.
        return order.order_line._trk_reportable().sorted(lambda l: (l.sequence, l.id))

    def _build_xlsx(self, orders):
        if xlsxwriter is None:
            raise UserError('The Excel library (xlsxwriter) is not installed on this server.')
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = book.add_worksheet('SO Tracking')
        head = book.add_format({
            'bold': True, 'bg_color': '#714B67', 'font_color': '#FFFFFF', 'border': 1,
            'text_wrap': True, 'valign': 'vcenter'})
        # Order row: shaded and bold, as PO Tracking's PO row.
        so_text = book.add_format({'bold': True, 'bg_color': '#F3E8F0', 'border': 1})
        so_num = book.add_format({'bold': True, 'bg_color': '#F3E8F0', 'border': 1, 'num_format': NUM})
        so_date = book.add_format({'bold': True, 'bg_color': '#F3E8F0', 'border': 1, 'num_format': DATE,
                                   'align': 'left'})
        cell_text = book.add_format({'border': 1})
        cell_num = book.add_format({'border': 1, 'num_format': NUM})
        cell_date = book.add_format({'border': 1, 'num_format': DATE, 'align': 'left'})
        # Product Name formats for the three row kinds _row_kind() tells
        # apart — the scooter is the prominent row a battery/charger is
        # handed over with, bold; a combo accessory reads as a sub-item of
        # that row, indented and smaller; anything sold on its own (a bike
        # with no combo, or a standalone battery/charger) is unchanged.
        cell_scooter_name = book.add_format({'border': 1, 'bold': True})
        cell_combo_child_name = book.add_format({
            'border': 1, 'italic': True, 'font_size': 9, 'font_color': '#555555', 'indent': 1})

        for col, (title, width) in enumerate(COLUMNS):
            sheet.write(0, col, title, head)
            sheet.set_column(col, col, width)
        sheet.set_row(0, 30)
        sheet.freeze_panes(1, 2)

        salesperson_labels = dict(orders._fields['x_actual_salesperson']._description_selection(self.env))
        stage_labels = dict(orders._fields['x_trk_stage']._description_selection(self.env))
        invoice_status_labels = dict(orders._fields['invoice_status']._description_selection(self.env))

        def write_date(row, col, value, fmt, blank_fmt):
            if value:
                sheet.write_datetime(row, col, fields.Datetime.context_timestamp(
                    self, value).replace(tzinfo=None), fmt)
            else:
                sheet.write(row, col, '', blank_fmt)

        row = 1
        for order in orders:
            lines = self._order_lines(order)
            # Sr. No. counts every physical row (the order row and each of
            # its product rows), as PO Tracking's sheet does.
            sheet.write(row, 0, row, so_text)
            sheet.write(row, 1, order.x_trk_quotation_no or '', so_text)
            write_date(row, 2, order.create_date, so_date, so_text)
            sheet.write(row, 3, order.x_trk_quotation_status or '', so_text)
            sheet.write(row, 4, order.partner_id.name or '', so_text)
            sheet.write(row, 5, salesperson_labels.get(order.x_actual_salesperson, ''), so_text)
            sheet.write(row, 6, order.x_trk_approval_status or '', so_text)
            sheet.write(row, 7, order.sale_order_number or '', so_text)
            write_date(row, 8, order.x_trk_so_date, so_date, so_text)
            sheet.write(row, 9, order.x_trk_approved_by or '', so_text)
            write_date(row, 10, order.x_trk_approval_date, so_date, so_text)
            sheet.write(row, 11, order.client_order_ref or '', so_text)
            for col in (12, 13, 14, 15, 16):  # product / model / colour / UoM: on the lines
                sheet.write(row, col, '', so_text)
            sheet.write_number(row, 17, order.x_trk_ordered_qty, so_num)
            sheet.write_number(row, 18, sum(lines.mapped('x_trk_gross_delivered_qty')), so_num)
            sheet.write_number(row, 19, sum(lines.mapped('x_trk_return_qty')), so_num)
            sheet.write_number(row, 20, order.x_trk_delivered_qty, so_num)
            sheet.write_number(row, 21, order.x_trk_pending_dispatch_qty, so_num)
            sheet.write(row, 22, order.x_trk_do_refs or '', so_text)
            write_date(row, 23, order.x_trk_dispatch_date, so_date, so_text)
            sheet.write(row, 24, order.x_trk_delivery_status or '', so_text)
            sheet.write(row, 25, order.x_trk_invoice_refs or '', so_text)
            sheet.write_number(row, 26, order.x_trk_invoiced_qty, so_num)
            sheet.write_number(row, 27, order.x_trk_to_invoice_qty, so_num)
            sheet.write(row, 28, '', so_text)  # unit price: per line only
            sheet.write_number(row, 29, order.amount_untaxed, so_num)
            sheet.write_number(row, 30, order.amount_tax, so_num)
            sheet.write_number(row, 31, order.amount_total, so_num)
            sheet.write(row, 32, invoice_status_labels.get(order.invoice_status, ''), so_text)
            sheet.write(row, 33, stage_labels.get(order.x_trk_stage, ''), so_text)
            row += 1
            if not self.include_lines:
                continue

            for line in lines:
                for col in range(len(COLUMNS)):
                    sheet.write_blank(row, col, None, cell_text)
                sheet.write(row, 0, row, cell_text)
                sheet.write(row, 12, line.x_trk_product_code or '', cell_text)
                kind = _row_kind(line)
                name_format = {
                    'scooter': cell_scooter_name, 'combo_child': cell_combo_child_name,
                }.get(kind, cell_text)
                sheet.write(row, 13, line.product_id.name or '', name_format)
                # Model/Colour describe the SCOOTER a combo accessory ships
                # with, not the accessory itself — blank on the accessory's
                # own row so Store reads "this battery belongs to the bike
                # above it".
                if kind != 'combo_child':
                    sheet.write(row, 14, line.x_report_bike_tmpl_id.name or '', cell_text)
                    sheet.write(row, 15, line.x_trk_colour or '', cell_text)
                sheet.write(row, 16, line.product_uom.name or '', cell_text)
                sheet.write_number(row, 17, line.product_uom_qty, cell_num)
                sheet.write_number(row, 18, line.x_trk_gross_delivered_qty, cell_num)
                sheet.write_number(row, 19, line.x_trk_return_qty, cell_num)
                sheet.write_number(row, 20, line.qty_delivered, cell_num)
                sheet.write_number(row, 21, line.x_trk_pending_dispatch_qty, cell_num)
                sheet.write(row, 22, line.x_trk_do_refs or '', cell_text)
                write_date(row, 23, line.x_trk_dispatch_date, cell_date, cell_text)
                sheet.write(row, 24, line.x_trk_delivery_status or '', cell_text)
                sheet.write(row, 25, line.x_trk_invoice_refs or '', cell_text)
                sheet.write_number(row, 26, line.qty_invoiced, cell_num)
                sheet.write_number(row, 27, line.qty_to_invoice, cell_num)
                sheet.write_number(row, 28, line.price_unit, cell_num)
                sheet.write_number(row, 29, line.price_subtotal, cell_num)
                sheet.write_number(row, 30, line.price_tax, cell_num)
                sheet.write_number(row, 31, line.price_total, cell_num)
                sheet.write(row, 32, invoice_status_labels.get(line.invoice_status, ''), cell_text)
                sheet.write(row, 33, stage_labels.get(line.x_trk_stage, ''), cell_text)
                row += 1
        book.close()
        return output.getvalue()

    def action_download(self):
        self.ensure_one()
        orders = self._orders()
        if not orders:
            raise UserError('No Sales Orders match: change the filters, or untick fewer of them.')
        content = self._build_xlsx(orders)
        attachment = self.env['ir.attachment'].create({
            'name': 'SO_Tracking_%s.xlsx' % fields.Date.context_today(self),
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
