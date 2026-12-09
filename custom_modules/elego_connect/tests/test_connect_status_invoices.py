# -*- coding: utf-8 -*-
"""The Sales Order status payload's invoice details for the dealer's books
(v18.0.1.4.0): invoiceStatus, and per invoice / credit note moveType,
reversedMoveId, amountUntaxed, amountTax and product lines.

    odoo-bin -d <throwaway db> -u elego_connect --test-enable \
        --test-tags /elego_connect:TestConnectStatusInvoices --stop-after-init
"""
import json
from datetime import date

from odoo.tests import HttpCase, TransactionCase, tagged


def _gst_group(env, rate, name):
    """An intra-state GST group tax (CGST + SGST halves), like l10n_in's."""
    half = rate / 2.0
    children = env['account.tax'].create([
        {'name': f'CGST {half:g}% (T)', 'amount': half, 'amount_type': 'percent', 'type_tax_use': 'none'},
        {'name': f'SGST {half:g}% (T)', 'amount': half, 'amount_type': 'percent', 'type_tax_use': 'none'},
    ])
    return env['account.tax'].create({
        'name': name,
        'amount_type': 'group',
        'type_tax_use': 'sale',
        'children_tax_ids': [(6, 0, children.ids)],
    })


@tagged('post_install', '-at_install')
class TestConnectStatusInvoices(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.gst5 = _gst_group(env, 5.0, 'GST 5% (T)')
        cls.igst18 = env['account.tax'].create({
            'name': 'IGST 18% (T)', 'amount': 18.0, 'amount_type': 'percent', 'type_tax_use': 'sale',
        })
        cls.partner = env['res.partner'].create({'name': 'Dealer P3'})
        cls.bike = env['product.product'].create({
            'name': 'Books Test Bike', 'list_price': 44162.0, 'invoice_policy': 'order',
        })
        cls.helmet = env['product.product'].create({
            'name': 'Books Test Helmet', 'list_price': 1000.0, 'invoice_policy': 'order',
        })

    def _order(self):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [
                (0, 0, {'product_id': self.bike.id, 'product_uom_qty': 2, 'price_unit': 44162.0,
                        'tax_id': [(6, 0, self.gst5.ids)]}),
                (0, 0, {'product_id': self.helmet.id, 'product_uom_qty': 1, 'price_unit': 1000.0,
                        'discount': 10.0, 'tax_id': [(6, 0, self.igst18.ids)]}),
            ],
        })
        order.action_confirm()
        return order

    def _invoiced_order(self):
        order = self._order()
        invoice = order._create_invoices()
        invoice.invoice_date = date(2026, 12, 5)
        invoice.action_post()
        return order, invoice

    def _payload(self, order):
        order.invalidate_recordset()
        # Exactly what the controller sends.
        return json.loads(json.dumps(order.connect_status_payload()))

    def test_invoice_status_before_and_after_invoicing(self):
        order = self._order()
        payload = self._payload(order)
        self.assertEqual(payload['invoiceStatus'], 'to invoice')
        self.assertEqual(payload['invoices'], [])

        order._create_invoices().action_post()
        self.assertEqual(self._payload(order)['invoiceStatus'], 'invoiced')

    def test_posted_invoice_has_amounts_and_lines(self):
        order, invoice = self._invoiced_order()
        [inv] = self._payload(order)['invoices']
        # The fields older consumers read are unchanged.
        self.assertEqual(inv['id'], invoice.id)
        self.assertEqual(inv['number'], invoice.name)
        self.assertEqual(inv['state'], 'posted')
        self.assertEqual(inv['invoiceDate'], '2026-12-05')
        self.assertAlmostEqual(inv['amountTotal'], 93802.2, places=2)

        self.assertEqual(inv['moveType'], 'out_invoice')
        self.assertIsNone(inv['reversedMoveId'])
        self.assertEqual(inv['amountUntaxed'], 89224.0)
        self.assertEqual(inv['amountTax'], 4578.2)

        bike, helmet = sorted(inv['lines'], key=lambda l: l['productName'])
        self.assertEqual(bike, {
            'odooProductId': self.bike.id,
            'productName': 'Books Test Bike',
            'quantity': 2.0,
            'priceUnit': 44162.0,
            'discount': 0.0,
            'priceSubtotal': 88324.0,
            'taxRate': 5.0,
            'taxAmount': 4416.2,
            'priceTotal': 92740.2,
        })
        self.assertEqual(helmet['odooProductId'], self.helmet.id)
        self.assertEqual(helmet['discount'], 10.0)
        self.assertEqual(helmet['priceSubtotal'], 900.0)
        self.assertEqual(helmet['taxRate'], 18.0)
        self.assertEqual(helmet['taxAmount'], 162.0)
        self.assertEqual(helmet['priceTotal'], 1062.0)
        # Lines add up to the invoice.
        self.assertAlmostEqual(sum(l['priceSubtotal'] for l in inv['lines']), inv['amountUntaxed'], places=2)
        self.assertAlmostEqual(sum(l['taxAmount'] for l in inv['lines']), inv['amountTax'], places=2)

    def test_credit_note_names_the_invoice_it_reverses(self):
        order, invoice = self._invoiced_order()
        refund = invoice._reverse_moves([{'invoice_date': date(2026, 12, 8)}])
        refund.action_post()

        payload = self._payload(order)
        by_id = {i['id']: i for i in payload['invoices']}
        self.assertEqual(set(by_id), {invoice.id, refund.id})
        credit = by_id[refund.id]
        self.assertEqual(credit['moveType'], 'out_refund')
        self.assertEqual(credit['reversedMoveId'], invoice.id)
        # Credit note amounts are positive, like amountTotal.
        self.assertEqual(credit['amountUntaxed'], 89224.0)
        self.assertEqual(credit['amountTax'], 4578.2)
        self.assertGreater(credit['amountTotal'], 0)
        self.assertEqual(len(credit['lines']), 2)
        self.assertIsNone(by_id[invoice.id]['reversedMoveId'])

    def test_credit_note_not_linked_to_the_order_lines_is_listed_once(self):
        # The Sales Return wizard (elegomotors_setup) creates the credit note
        # with reversed_entry_id but without sale_line_ids on its lines.
        order, invoice = self._invoiced_order()
        refund = self.env['account.move'].create({
            'move_type': 'out_refund',
            'partner_id': self.partner.id,
            'invoice_origin': invoice.name,
            'reversed_entry_id': invoice.id,
            'invoice_date': date(2026, 12, 9),
            'invoice_line_ids': [(0, 0, {
                'product_id': self.bike.id, 'quantity': 1, 'price_unit': 44162.0,
                'tax_ids': [(6, 0, self.gst5.ids)],
            })],
        })
        self.assertNotIn(refund, order.invoice_ids)

        draft = [i for i in self._payload(order)['invoices'] if i['id'] == refund.id]
        self.assertEqual(len(draft), 1)
        self.assertEqual(draft[0]['state'], 'draft')
        self.assertIsNone(draft[0]['lines'])  # a draft's lines can still change

        refund.action_post()
        posted = [i for i in self._payload(order)['invoices'] if i['id'] == refund.id]
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]['reversedMoveId'], invoice.id)
        self.assertEqual(posted[0]['amountUntaxed'], 44162.0)
        self.assertEqual(posted[0]['amountTax'], 2208.1)
        self.assertEqual(posted[0]['lines'][0]['taxAmount'], 2208.1)


@tagged('post_install', '-at_install')
class TestConnectStatusRoute(HttpCase):
    """GET /elegomotors/connect/orders/<id>/status carries the new fields."""

    def test_status_route(self):
        client = self.env['elegomotors.connect.api.client'].create({'name': 'Test Connect client P3'})
        client.write({'client_id': 'conn_test_status_p3'})
        token = self.env['elegomotors.connect.api.client'].issue_token(client.client_id)[0]
        partner = self.env['res.partner'].create({'name': 'Dealer P3 route'})
        product = self.env['product.product'].create({'name': 'Route Bike', 'invoice_policy': 'order'})
        order = self.env['sale.order'].create({
            'partner_id': partner.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_uom_qty': 1,
                                   'price_unit': 100.0, 'tax_id': [(6, 0, [])]})],
        })
        order.action_confirm()
        invoice = order._create_invoices()
        invoice.action_post()

        response = self.url_open(
            f'/elegomotors/connect/orders/{order.id}/status',
            headers={'Authorization': f'Bearer {token}'},
        )
        body = response.json()
        self.assertEqual(body['invoiceStatus'], 'invoiced')
        [inv] = body['invoices']
        self.assertEqual(inv['moveType'], 'out_invoice')
        self.assertEqual(inv['amountUntaxed'], 100.0)
        self.assertEqual(inv['amountTax'], 0.0)
        self.assertEqual(inv['lines'][0]['odooProductId'], product.id)
        self.assertEqual(inv['lines'][0]['taxRate'], 0.0)
