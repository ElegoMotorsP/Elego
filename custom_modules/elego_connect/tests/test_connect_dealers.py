# -*- coding: utf-8 -*-
"""POST /elegomotors/connect/dealers stores the dealer's address and GST state
(Connect E2E FND-06), so the tax invoice prints the receiver's address, State
and State Code, and l10n_in has a place of supply.

    odoo-bin -d <db> -u elego_connect --test-enable --test-tags /elego_connect --stop-after-init
"""
import json

from odoo.tests import HttpCase, TransactionCase, tagged


def _maharashtra(env):
    return env['res.country.state'].search([
        ('country_id.code', '=', 'IN'), ('l10n_in_tin', '=', '27'),
    ], limit=1)


@tagged('post_install', '-at_install')
class TestConnectDealerAddress(TransactionCase):

    def setUp(self):
        super().setUp()
        if not _maharashtra(self.env):
            self.skipTest('l10n_in states not loaded in this database')
        self.Partner = self.env['res.partner']

    def test_state_from_gst_code_or_gstin(self):
        mh = _maharashtra(self.env)
        self.assertEqual(self.Partner._connect_india_state('27'), mh)
        self.assertEqual(self.Partner._connect_india_state(None, gstin='27AAECE1205B1ZF'), mh)
        # An explicit code wins over the GSTIN.
        ka = self.Partner._connect_india_state('29', gstin='27AAECE1205B1ZF')
        self.assertEqual(ka.l10n_in_tin, '29')
        self.assertFalse(self.Partner._connect_india_state('xx'))
        self.assertFalse(self.Partner._connect_india_state(None))

    def test_address_vals_only_carry_what_was_sent(self):
        mh = _maharashtra(self.env)
        vals = self.Partner._connect_dealer_address_vals({
            'street': 'Shop 12, Karve Road', 'city': 'Pune', 'zip': '411038', 'stateCode': '27',
        })
        self.assertEqual(vals, {
            'street': 'Shop 12, Karve Road', 'city': 'Pune', 'zip': '411038',
            'state_id': mh.id, 'country_id': mh.country_id.id,
        })
        # Nothing sent → nothing written (a re-sync never blanks Odoo's address).
        self.assertEqual(self.Partner._connect_dealer_address_vals({}), {})


@tagged('post_install', '-at_install')
class TestConnectDealersHttp(HttpCase):

    def setUp(self):
        super().setUp()
        Client = self.env['elegomotors.connect.api.client']
        client = Client.create({'name': 'Dealers test client'})
        client.action_generate_credentials()
        token, _ttl = Client.issue_token(client.client_id)
        self.headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
        self.mh = _maharashtra(self.env)
        if not self.mh:
            self.skipTest('l10n_in states not loaded in this database')

    def _provision(self, **extra):
        body = {
            'dealerCode': 'ZZ-TST-901', 'legalName': 'ZZ Test Motors', 'ownerName': 'ZZ Owner',
            'mobile': '+919000099901', **extra,
        }
        res = self.url_open('/elegomotors/connect/dealers', data=json.dumps(body), headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        return self.env['res.partner'].browse(res.json()['odooPartnerId'])

    def test_dealer_gets_address_state_and_country(self):
        partner = self._provision(street='Shop 12, Karve Road', city='Pune', zip='411038', stateCode='27')
        self.assertEqual(partner.street, 'Shop 12, Karve Road')
        self.assertEqual(partner.city, 'Pune')
        self.assertEqual(partner.zip, '411038')
        self.assertEqual(partner.state_id, self.mh)
        self.assertEqual(partner.country_id.code, 'IN')
        owner = partner.child_ids.filtered(lambda c: c.type == 'contact')
        self.assertEqual(owner.mobile, '+919000099901', 'the owner contact carries the mobile too')

    def test_resync_without_address_keeps_odoo_address(self):
        partner = self._provision(street='Shop 12, Karve Road', city='Pune', zip='411038', stateCode='27')
        again = self._provision()
        self.assertEqual(again, partner, 'idempotent on the dealer code')
        partner.invalidate_recordset()
        self.assertEqual(partner.street, 'Shop 12, Karve Road')
        self.assertEqual(partner.state_id, self.mh)
