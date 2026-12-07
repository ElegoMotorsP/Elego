# -*- coding: utf-8 -*-
"""Sales Order approval / rejection requested from Elego Connect is recorded as
the real person, not "Public user" (E2E-1205 orders D15).

    odoo-bin -d <throwaway db> -u elego_connect --test-enable \
        --test-tags /elego_connect:TestConnectOrderApproval --stop-after-init
"""
import json

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestConnectOrderApproval(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        client = cls.env['elegomotors.connect.api.client'].create({'name': 'Test Connect client'})
        client.write({'client_id': 'conn_test_order_approval'})
        cls.token = cls.env['elegomotors.connect.api.client'].issue_token(client.client_id)[0]
        cls.approver = cls.env['res.users'].create({
            'name': 'Accounts Tester D15',
            'login': 'accounts_d15@elego.example',
            'email': 'accounts_d15@elego.example',
        })
        cls.partner = cls.env['res.partner'].create({'name': 'Dealer D15'})
        cls.product = cls.env['product.product'].create({'name': 'Bike D15', 'list_price': 100.0})

    def _pending_order(self):
        order = self.env['sale.order'].sudo().create({
            'partner_id': self.partner.id,
            'order_line': [(0, 0, {'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': 100.0})],
        })
        order.action_confirm()
        self.assertTrue(order.pending_approval)
        return order

    def _post(self, path, body):
        response = self.url_open(
            path,
            data=json.dumps(body),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {self.token}'},
        )
        return response.status_code, response.json()

    def _bodies(self, order):
        return order.message_ids.mapped('body')

    def test_approval_is_recorded_as_the_odoo_user_with_that_login(self):
        order = self._pending_order()
        status, payload = self._post(f'/elegomotors/connect/orders/{order.id}/approve', {
            'approver': 'accounts',
            'actorLabel': 'Accounts Tester D15 (Accounts Executive)',
            # Case differs from the stored login on purpose.
            'actorLogin': 'Accounts_D15@elego.example',
        })
        self.assertEqual(status, 200)
        self.assertFalse(payload['pendingApproval'])
        order.invalidate_recordset()
        self.assertTrue(order.approval_accounts)
        note = order.message_ids.filtered(lambda m: 'Accounts approval recorded by' in (m.body or ''))
        self.assertTrue(note)
        self.assertIn('Accounts Tester D15', note[0].body)
        self.assertEqual(note[0].author_id, self.approver.partner_id)
        self.assertFalse(any('Public user' in (b or '') for b in self._bodies(order)))

    def test_someone_without_an_odoo_account_is_recorded_as_the_system_user(self):
        order = self._pending_order()
        status, _payload = self._post(f'/elegomotors/connect/orders/{order.id}/reject', {
            'reason': 'Credit limit exceeded',
            'actorLabel': 'Someone (Sales Executive)',
            'actorLogin': 'nobody_d15@elego.example',
        })
        self.assertEqual(status, 200)
        bodies = ' '.join(b or '' for b in self._bodies(order))
        self.assertIn('rejected by OdooBot', bodies)
        self.assertIn('Requested via Elego Connect by Someone (Sales Executive)', bodies)
        self.assertNotIn('Public user', bodies)

    def test_a_like_wildcard_in_the_login_never_matches_another_user(self):
        order = self._pending_order()
        self._post(f'/elegomotors/connect/orders/{order.id}/approve', {
            'approver': 'md', 'actorLabel': 'X', 'actorLogin': 'accounts%',
        })
        note = order.message_ids.filtered(lambda m: 'MD approval recorded by' in (m.body or ''))
        self.assertTrue(note)
        self.assertNotIn('Accounts Tester D15', note[0].body)
