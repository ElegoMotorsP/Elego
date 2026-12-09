# -*- coding: utf-8 -*-
"""SO Tracking report: one row per Sales Order on screen (order roll-up of the
line figures), Quotation -> Approval -> Dispatch -> Invoice, mirroring PO
Tracking on the sales side; the Excel lists each order's lines under its row."""
import base64
import io
import re
import zipfile
import xml.etree.ElementTree as ET

from odoo import Command
from odoo.tests.common import TransactionCase, tagged

from ..models.bom_sheet_utils import read_table

_MAIN = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def _col_letters_to_index(ref):
    letters = re.match(r'[A-Za-z]+', ref or '')
    idx = 0
    for ch in letters.group(0).upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _style_of_first_matching_cell(xlsx_bytes, column_index, text):
    """bold/italic/indent of the first cell in `column_index` (0-based) whose
    resolved text equals `text` — read straight from the raw worksheet +
    styles XML (stdlib only: zipfile + ElementTree), the same approach
    bom_sheet_utils.py uses to read a BOM sheet back, since neither xlrd nor
    openpyxl is guaranteed to be on an Odoo.sh container."""
    zf = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
    strings = []
    try:
        root = ET.fromstring(zf.read('xl/sharedStrings.xml'))
        for si in root.findall(_MAIN + 'si'):
            strings.append(''.join(t.text or '' for t in si.iter(_MAIN + 't')))
    except KeyError:
        pass

    sheet_root = ET.fromstring(zf.read('xl/worksheets/sheet1.xml'))
    target_s = None
    for row in sheet_root.iter(_MAIN + 'row'):
        for c in row.findall(_MAIN + 'c'):
            if _col_letters_to_index(c.get('r')) != column_index:
                continue
            v = c.find(_MAIN + 'v')
            if v is None or v.text is None:
                continue
            value = strings[int(v.text)] if c.get('t') == 's' else v.text
            if value == text:
                target_s = int(c.get('s', 0))
                break
        if target_s is not None:
            break
    if target_s is None:
        raise AssertionError('cell with text %r not found in column %s' % (text, column_index))

    styles_root = ET.fromstring(zf.read('xl/styles.xml'))
    fonts = [
        {'bold': f.find(_MAIN + 'b') is not None, 'italic': f.find(_MAIN + 'i') is not None}
        for f in styles_root.find(_MAIN + 'fonts')
    ]
    xfs = []
    for xf in styles_root.find(_MAIN + 'cellXfs'):
        alignment = xf.find(_MAIN + 'alignment')
        xfs.append({
            'font_id': int(xf.get('fontId', 0)),
            'indent': int(alignment.get('indent', 0)) if alignment is not None else 0,
        })
    font = fonts[xfs[target_s]['font_id']]
    return {'bold': font['bold'], 'italic': font['italic'], 'indent': xfs[target_s]['indent']}


@tagged('post_install', '-at_install')
class TestSoTrackingReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        cls.warehouse = env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.customer = env['res.partner'].create({'name': 'ZZ Test Tracking Customer'})
        cls.product = env['product.product'].create({
            'name': 'ZZ Test Trackable Product', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 100.0,
        })

    def _quotation(self, qty=10):
        return self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'x_actual_salesperson': 'priyanka_sutar',
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': qty, 'price_unit': 100.0,
            })],
        })

    def _line(self, order):
        return order.order_line.filtered(lambda l: l.product_id == self.product)

    def test_quotation_not_yet_submitted_is_quotation_pending(self):
        order = self._quotation()
        line = self._line(order)
        self.assertEqual(line.x_trk_stage, 'quotation')
        self.assertEqual(line.x_trk_approval_status, 'Not Submitted')
        self.assertEqual(line.x_trk_quotation_no, order.name)
        self.assertFalse(line.x_trk_so_no)

    def test_accept_and_approve_moves_through_the_stages(self):
        order = self._quotation()
        line = self._line(order)
        order.state = 'sent'  # skip the actual mail-send flow, not under test here
        order.action_mark_accepted()
        self.assertEqual(line.x_trk_stage, 'approval')
        self.assertEqual(line.x_trk_approval_status, 'Pending')
        self.assertTrue(line.x_trk_quotation_no, 'the quotation-era number is kept')
        self.assertTrue(line.x_trk_so_no, 'renamed to its SO number at acceptance')

        order.action_approve_accounts()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(line.x_trk_approval_status, 'Approved')
        self.assertEqual(line.x_trk_approved_by, 'Accounts (Rajshri)')
        self.assertTrue(line.x_trk_approval_date)
        self.assertTrue(line.x_trk_so_date)
        self.assertEqual(line.x_trk_stage, 'dispatch_pending', 'approved, nothing delivered yet')
        # Confirming the SO already created the outgoing delivery picking (standard
        # Odoo behaviour) — it just isn't validated yet, so this reads "Pending",
        # not "Not Created" (that status is for a line with no delivery at all).
        self.assertEqual(line.x_trk_delivery_status, 'Pending')

    def test_rejection_shows_as_rejected_until_resubmitted(self):
        order = self._quotation()
        line = self._line(order)
        order.state = 'sent'  # skip the actual mail-send flow, not under test here
        order.action_mark_accepted()
        order._do_reject('Price needs revision')
        self.assertEqual(order.state, 'draft')
        self.assertEqual(line.x_trk_stage, 'rejected')
        self.assertEqual(line.x_trk_approval_status, 'Rejected')

    def _delivered_order(self, qty=10, delivered=6):
        order = self._quotation(qty)
        order.state = 'sent'  # skip the actual mail-send flow, not under test here
        order.action_mark_accepted()
        order.action_approve_accounts()
        picking = order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        picking.move_ids.quantity = delivered
        picking.move_ids.picked = True
        picking.with_context(cancel_backorder=True)._action_done()
        return order, self._line(order)

    def test_partial_dispatch_then_full_dispatch_pending_invoice(self):
        order, line = self._delivered_order(qty=10, delivered=6)
        self.assertAlmostEqual(line.x_trk_gross_delivered_qty, 6.0)
        self.assertAlmostEqual(line.qty_delivered, 6.0)
        self.assertAlmostEqual(line.x_trk_pending_dispatch_qty, 4.0)
        self.assertEqual(line.x_trk_delivery_status, 'Partial')
        self.assertEqual(line.x_trk_stage, 'partial_dispatch')
        self.assertTrue(line.x_trk_do_refs)

    def test_fully_invoiced_line_is_completed(self):
        order, line = self._delivered_order(qty=10, delivered=10)
        self.assertEqual(line.x_trk_stage, 'invoice_pending')
        invoice = order._create_invoices()
        invoice.action_post()
        self.assertAlmostEqual(line.qty_invoiced, 10.0)
        self.assertEqual(line.x_trk_stage, 'completed')
        self.assertIn(invoice.name, line.x_trk_invoice_refs)

    def test_cancelled_order_line_is_cancelled_stage(self):
        order = self._quotation()
        line = self._line(order)
        order._action_cancel()
        self.assertEqual(line.x_trk_stage, 'cancelled')
        self.assertAlmostEqual(line.x_trk_pending_dispatch_qty, 0.0)

    def test_order_row_rolls_up_its_lines(self):
        order, line = self._delivered_order(qty=10, delivered=6)
        self.assertAlmostEqual(order.x_trk_ordered_qty, 10.0)
        self.assertAlmostEqual(order.x_trk_delivered_qty, 6.0)
        self.assertAlmostEqual(order.x_trk_pending_dispatch_qty, 4.0)
        self.assertEqual(order.x_trk_delivery_status, 'Partial')
        self.assertEqual(order.x_trk_stage, 'partial_dispatch')
        self.assertEqual(order.x_trk_do_refs, line.x_trk_do_refs)
        self.assertIn(self.product.name, order.x_trk_products)

    def test_order_stage_is_its_least_advanced_line(self):
        order = self._quotation(qty=5)
        other = self.env['product.product'].create({
            'name': 'ZZ Test Second Product', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'invoice_policy': 'delivery', 'list_price': 10.0,
        })
        order.order_line = [Command.create({'product_id': other.id, 'product_uom_qty': 2, 'price_unit': 10.0})]
        self.assertEqual(order.x_trk_stage, 'quotation')
        order.state = 'sent'  # skip the actual mail-send flow, not under test here
        order.action_mark_accepted()
        order.action_approve_accounts()
        picking = order.picking_ids.filtered(lambda p: p.picking_type_code == 'outgoing')
        first = picking.move_ids.filtered(lambda m: m.product_id == self.product)
        first.quantity = 5
        first.picked = True
        picking.with_context(cancel_backorder=False)._action_done()
        self.assertEqual(self._line(order).x_trk_stage, 'invoice_pending')
        self.assertEqual(order.x_trk_stage, 'partial_dispatch',
                         'one line fully dispatched, the other not yet: the order is part-dispatched')

    def test_cancelled_order_is_cancelled_stage(self):
        order = self._quotation()
        order._action_cancel()
        self.assertEqual(order.x_trk_stage, 'cancelled')
        self.assertEqual(order.x_trk_delivery_status, 'Cancelled')

    def test_client_excel_has_the_order_row_then_its_lines(self):
        order, line = self._delivered_order(qty=5, delivered=5)
        wizard = self.env['elegomotors.so.tracking.export'].create({'order_ids': [Command.set(order.ids)]})
        action = wizard.action_download()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        attachment = self.env['ir.attachment'].browse(
            int(action['url'].split('/web/content/')[1].split('?')[0]))
        grid = read_table(base64.b64decode(attachment.datas))
        header = grid[0]
        col = {name: idx for idx, name in enumerate(header)}
        for expected in ('Quotation No.', 'Customer', 'Product Name', 'Current Stage'):
            self.assertIn(expected, header)
        order_row, line_row = grid[1], grid[2]
        self.assertEqual(order_row[col['Quotation No.']], order.x_trk_quotation_no)
        self.assertEqual(order_row[col['Customer']], self.customer.name)
        self.assertFalse(order_row[col['Product Name']], 'products are on the rows under the order')
        self.assertEqual(line_row[col['Product Name']], self.product.name)
        self.assertFalse(line_row[col['Customer']], 'the order columns are written once, on the order row')

    def test_client_excel_order_rows_only(self):
        order, line = self._delivered_order(qty=5, delivered=5)
        wizard = self.env['elegomotors.so.tracking.export'].create(
            {'order_ids': [Command.set(order.ids)], 'include_lines': False})
        action = wizard.action_download()
        attachment = self.env['ir.attachment'].browse(
            int(action['url'].split('/web/content/')[1].split('?')[0]))
        grid = [r for r in read_table(base64.b64decode(attachment.datas)) if any(r)]
        self.assertEqual(len(grid), 2, 'header + one order row, no product rows')


@tagged('post_install', '-at_install')
class TestSoTrackingExportGrouping(TransactionCase):
    """The Excel's visual grouping of a scooter with its own combo battery/
    charger (task: 'Improve Sales Order Tracking Excel Report – Product
    Grouping & Display'). Grouping is never guessed from a product's name
    or category — only from the two fields the rest of the codebase
    already uses for exactly this relationship (see _row_kind() in
    so_tracking_export.py): x_is_ego_bike on the product template (is this
    line a scooter at all), and x_is_combo_item on the line itself (set by
    the "Add Bike Combo" wizard — combo_price.py — only on a battery/
    charger added alongside a bike, never on one sold standalone)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.customer = env['res.partner'].create({'name': 'ZZ Test Grouping Customer'})
        cls.bike_one = env['product.product'].create({
            'name': 'ZZ Test Bike One', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'x_is_ego_bike': True, 'x_serial_prefix': 'ZZT1', 'list_price': 1000.0,
        })
        cls.battery_one = env['product.product'].create({
            'name': 'ZZ Test Battery One', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'list_price': 50.0,
        })
        cls.charger_one = env['product.product'].create({
            'name': 'ZZ Test Charger One', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'list_price': 20.0,
        })
        cls.bike_two = env['product.product'].create({
            'name': 'ZZ Test Bike Two', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'x_is_ego_bike': True, 'x_serial_prefix': 'ZZT2', 'list_price': 1200.0,
        })
        cls.battery_two = env['product.product'].create({
            'name': 'ZZ Test Battery Two', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'list_price': 60.0,
        })
        cls.charger_two = env['product.product'].create({
            'name': 'ZZ Test Charger Two', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'list_price': 25.0,
        })
        # Name deliberately echoes a real combo battery ("Battery Pack...")
        # to prove the row is told apart by x_is_combo_item, never by its
        # name looking like a battery — the task's explicit warning
        # ("Do not associate products based only on their product category
        # or name").
        cls.standalone_battery = env['product.product'].create({
            'name': 'ZZ Test Standalone Battery Pack', 'type': 'consu', 'is_storable': True,
            'sale_ok': True, 'list_price': 55.0,
        })

    def _mixed_order(self):
        return self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'x_actual_salesperson': 'priyanka_sutar',
            'order_line': [
                Command.create({'product_id': self.bike_one.id, 'product_uom_qty': 1,
                                 'price_unit': 1000.0, 'sequence': 10}),
                Command.create({'product_id': self.battery_one.id, 'product_uom_qty': 1,
                                 'price_unit': 0.0, 'sequence': 11, 'x_is_combo_item': True}),
                Command.create({'product_id': self.charger_one.id, 'product_uom_qty': 1,
                                 'price_unit': 0.0, 'sequence': 12, 'x_is_combo_item': True}),
                Command.create({'product_id': self.bike_two.id, 'product_uom_qty': 2,
                                 'price_unit': 1200.0, 'sequence': 20}),
                Command.create({'product_id': self.battery_two.id, 'product_uom_qty': 2,
                                 'price_unit': 0.0, 'sequence': 21, 'x_is_combo_item': True}),
                Command.create({'product_id': self.charger_two.id, 'product_uom_qty': 2,
                                 'price_unit': 0.0, 'sequence': 22, 'x_is_combo_item': True}),
                Command.create({'product_id': self.standalone_battery.id, 'product_uom_qty': 3,
                                 'price_unit': 55.0, 'sequence': 30}),
            ],
        })

    def _export_xlsx(self, order):
        wizard = self.env['elegomotors.so.tracking.export'].create(
            {'order_ids': [Command.set(order.ids)]})
        action = wizard.action_download()
        attachment = self.env['ir.attachment'].browse(
            int(action['url'].split('/web/content/')[1].split('?')[0]))
        return base64.b64decode(attachment.datas)

    def _grid(self, xlsx_bytes):
        """Header map and the product rows only — the shaded order row above
        them has no Product Name. Short rows are padded so a trailing blank
        cell reads as ''."""
        grid = read_table(xlsx_bytes)
        header = grid[0]
        col = {name: idx for idx, name in enumerate(header)}
        width = len(header)
        rows = [list(r) + [''] * (width - len(r)) for r in grid[1:] if r]
        rows = [r for r in rows if r[col['Product Name']]]
        return col, rows

    def test_rows_stay_in_creation_order_scooter_then_its_own_combo(self):
        order = self._mixed_order()
        col, rows = self._grid(self._export_xlsx(order))
        names = [row[col['Product Name']] for row in rows]
        self.assertEqual(names, [
            'ZZ Test Bike One', 'ZZ Test Battery One', 'ZZ Test Charger One',
            'ZZ Test Bike Two', 'ZZ Test Battery Two', 'ZZ Test Charger Two',
            'ZZ Test Standalone Battery Pack',
        ], "each scooter is immediately followed by its own combo battery/charger, "
           "in Sales Order line order — never resorted by product name/category")

    def test_multiple_scooters_each_keep_their_own_battery_and_charger_qty(self):
        order = self._mixed_order()
        col, rows = self._grid(self._export_xlsx(order))
        by_name = {row[col['Product Name']]: row for row in rows}
        self.assertEqual(by_name['ZZ Test Bike One'][col['Ordered Qty']], 1.0)
        self.assertEqual(by_name['ZZ Test Battery One'][col['Ordered Qty']], 1.0)
        self.assertEqual(by_name['ZZ Test Charger One'][col['Ordered Qty']], 1.0)
        self.assertEqual(by_name['ZZ Test Bike Two'][col['Ordered Qty']], 2.0)
        self.assertEqual(by_name['ZZ Test Battery Two'][col['Ordered Qty']], 2.0)
        self.assertEqual(by_name['ZZ Test Charger Two'][col['Ordered Qty']], 2.0)

    def test_combo_battery_and_charger_blank_model_and_colour(self):
        order = self._mixed_order()
        col, rows = self._grid(self._export_xlsx(order))
        by_name = {row[col['Product Name']]: row for row in rows}
        for name in ('ZZ Test Battery One', 'ZZ Test Charger One',
                     'ZZ Test Battery Two', 'ZZ Test Charger Two'):
            row = by_name[name]
            self.assertFalse(row[col['Model']], '%s: Model is the scooter\'s, blank on its own row' % name)
            self.assertFalse(row[col['Colour']], '%s: Colour is the scooter\'s, blank on its own row' % name)

    def test_scooter_row_keeps_its_own_model(self):
        order = self._mixed_order()
        col, rows = self._grid(self._export_xlsx(order))
        by_name = {row[col['Product Name']]: row for row in rows}
        self.assertEqual(by_name['ZZ Test Bike One'][col['Model']], 'ZZ Test Bike One')
        self.assertEqual(by_name['ZZ Test Bike Two'][col['Model']], 'ZZ Test Bike Two')

    def test_standalone_product_keeps_its_quantity_and_is_not_blanked(self):
        """Not added via the combo wizard (x_is_combo_item=False), despite a
        name that echoes a real combo battery — must read as a normal row,
        not folded under either scooter, and not blanked like a real combo
        child's Model/Colour cells."""
        order = self._mixed_order()
        col, rows = self._grid(self._export_xlsx(order))
        by_name = {row[col['Product Name']]: row for row in rows}
        row = by_name['ZZ Test Standalone Battery Pack']
        self.assertEqual(row[col['Ordered Qty']], 3.0)
        self.assertEqual(row[col['Model']], 'ZZ Test Standalone Battery Pack')

    def test_scooter_row_is_bold_and_not_indented(self):
        order = self._mixed_order()
        style = _style_of_first_matching_cell(self._export_xlsx(order), 13, 'ZZ Test Bike Two')
        self.assertTrue(style['bold'], 'the scooter is the primary, visually prominent row')
        self.assertFalse(style['indent'])

    def test_combo_child_is_indented_or_italic_and_never_bold(self):
        order = self._mixed_order()
        xlsx_bytes = self._export_xlsx(order)
        for name in ('ZZ Test Battery Two', 'ZZ Test Charger Two'):
            style = _style_of_first_matching_cell(xlsx_bytes, 13, name)
            self.assertFalse(style['bold'], '%s: a combo accessory is not bold — only the scooter is' % name)
            self.assertTrue(style['italic'] or style['indent'],
                             '%s: a combo accessory reads as a sub-item of its scooter' % name)

    def test_standalone_product_is_plain_not_bold_not_indented(self):
        """Guards against a name-based shortcut: this product's name looks
        exactly like a combo battery's, but it must render as an ordinary
        row, matching any other independently sold product."""
        order = self._mixed_order()
        style = _style_of_first_matching_cell(
            self._export_xlsx(order), 13, 'ZZ Test Standalone Battery Pack')
        self.assertFalse(style['bold'])
        self.assertFalse(style['italic'])
        self.assertFalse(style['indent'])
