# -*- coding: utf-8 -*-
"""POST /elegomotors/warranty/unregister — the inverse of register, for a
dealer sale returned or cancelled in Elego Connect (v18.0.1.4.0) — and
registering the bike again for its next sale.

    odoo-bin -d <throwaway db> -u elego_connect --test-enable \
        --test-tags /elego_connect:TestWarrantyUnregister --stop-after-init
"""
import json

from odoo.tests import HttpCase, tagged

from .test_warranty_connect import _setup_bike


@tagged('post_install', '-at_install')
class TestWarrantyUnregister(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.lot, cls.seller, cls.other_dealer, cls.registration = _setup_bike(env, 'U')
        cls.lot.x_motor_serial = 'MOT-U-0001'
        if not env['elegomotors.warranty.policy.rule']._find_rule('motor', 'bundled'):
            env['elegomotors.warranty.policy.rule'].create({
                'component': 'motor', 'context': 'bundled', 'duration_months': 24,
            })
        client = env['elegomotors.warranty.api.client'].create({'name': 'Test client U'})
        client.write({'client_id': 'wty_test_unregister'})
        cls.token = env['elegomotors.warranty.api.client'].issue_token(client.client_id)[0]
        cls.Registration = env['elegomotors.warranty.registration']

    def _post(self, path, body):
        response = self.url_open(
            path,
            data=json.dumps(body),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {self.token}'},
        )
        self.env.invalidate_all()
        return response.status_code, response.json()

    def _unregister(self, **over):
        return self._post('/elegomotors/warranty/unregister', {
            'chassisNumber': self.lot.name,
            'dealerCode': self.seller.x_dealer_code,
            'invoiceNumber': 'RI-U',
            'reason': 'Sale returned: customer cancelled the booking',
            'actorLabel': 'Owner U (Dealer owner)',
            **over,
        })

    def _register_body(self, **over):
        return {
            'chassisNumber': self.lot.name,
            'dealerCode': self.seller.x_dealer_code,
            'invoiceNumber': 'RI-U-2',
            'invoiceDate': '2026-12-09',
            'customerName': 'Second Customer',
            'customerMobile': '9000000002',
            **over,
        }

    def test_unregister_keeps_the_registration_with_who_when_why(self):
        # The frame chassis, in lower case, identifies the bike too.
        status, body = self._unregister(chassisNumber=self.lot.x_chassis_serial.lower())
        self.assertEqual(status, 200)
        self.assertNotIn('error', body)
        self.assertEqual(body['chassisNumber'], self.lot.name)
        self.assertTrue(body['unregisteredAt'].endswith('Z'))
        self.assertEqual([r['status'] for r in body['registrations']], ['unregistered'])
        self.assertEqual(body['registrations'][0]['component'], 'motor')
        self.assertEqual(body['openClaims'], [])

        reg = self.registration
        self.assertTrue(reg.exists())
        self.assertEqual(reg.state, 'unregistered')
        self.assertEqual(reg.warranty_status, 'unregistered')
        self.assertEqual(reg.unregistered_by, 'Owner U (Dealer owner)')
        self.assertEqual(reg.unregister_reason, 'Sale returned: customer cancelled the booking')
        self.assertEqual(reg.unregister_client_id, 'wty_test_unregister')
        self.assertTrue(reg.unregistered_at)
        self.assertTrue(any('customer cancelled the booking' in (m.body or '') for m in reg.message_ids))
        self.assertIn(reg, self.Registration.search([('warranty_status', '=', 'unregistered')]))
        self.assertNotIn(reg, self.Registration.search([('warranty_status', '=', 'active')]))
        self.assertIn(reg, self.Registration.search([('warranty_status', '!=', 'active')]))

    def test_retry_is_already_unregistered(self):
        self._unregister()
        status, body = self._unregister()
        self.assertEqual(status, 200)
        self.assertEqual(body['error'], 'already_unregistered')
        self.assertEqual(body['chassisNumber'], self.lot.name)
        self.assertTrue(body['unregisteredAt'])

    def test_business_errors(self):
        _, body = self._unregister(chassisNumber='NO-SUCH-BIKE')
        self.assertEqual(body, {'error': 'invalid_chassis_number'})
        _, body = self._unregister(dealerCode='NOPE-0')
        self.assertEqual(body, {'error': 'invalid_dealer_code'})
        _, body = self._unregister(dealerCode=self.other_dealer.x_dealer_code)
        self.assertEqual(body['error'], 'dealer_mismatch')
        _, body = self._unregister(invoiceNumber='RI-OTHER')
        self.assertEqual(body['error'], 'invoice_mismatch')
        status, body = self._unregister(reason='  ')
        self.assertEqual(status, 400)
        self.assertEqual(body, {'error': 'missing_fields', 'fields': ['reason']})
        # None of those touched the registration.
        self.assertEqual(self.registration.state, 'active')

        unsold = self.env['stock.lot'].create({'name': 'WTU-2612-0002', 'product_id': self.lot.product_id.id})
        _, body = self._unregister(chassisNumber=unsold.name)
        self.assertEqual(body, {'error': 'not_registered'})

        self.registration.write({'state': 'voided', 'void_reason': 'Misuse'})
        _, body = self._unregister()
        self.assertEqual(body['error'], 'not_registered')
        self.assertIn('voided', body['message'])

    def test_invoice_number_is_optional_and_case_insensitive(self):
        _, body = self._unregister(invoiceNumber='ri-u')
        self.assertNotIn('error', body)

    def test_open_claims_are_reported_not_changed(self):
        claim = self.env['elegomotors.warranty.claim'].create({
            'registration_id': self.registration.id,
            'faulty_part_name': 'motor',
            'reason': 'Motor noise',
            'claim_type': 'replace',
            'repair_location': 'sent_to_hq',
            'state': 'submitted',
        })
        _, body = self._unregister(invoiceNumber=None)
        self.assertEqual(body['openClaims'], [{'claimNumber': claim.claim_number, 'status': 'submitted'}])
        self.assertEqual(claim.state, 'submitted')

    def test_bike_can_be_registered_again_after_unregister(self):
        # Before: registered, so register refuses exactly as it always did.
        _, body = self._post('/elegomotors/warranty/register', self._register_body())
        self.assertEqual(body, {'error': 'already_registered'})

        self._unregister()
        _, body = self._post('/elegomotors/warranty/status', {'chassisNumber': self.lot.name})
        self.assertEqual(body, {'error': 'not_registered', 'unregistered': True})

        status, body = self._post('/elegomotors/warranty/register', self._register_body())
        self.assertEqual(status, 200)
        self.assertNotIn('error', body)
        self.assertEqual([r['component'] for r in body['registrations']], ['motor'])
        self.assertEqual(body['registrations'][0]['status'], 'active')
        fresh = self.Registration.search([('chassis_number', '=', self.lot.name), ('state', '=', 'active')])
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh.invoice_number, 'RI-U-2')
        self.assertEqual(fresh.customer_name, 'Second Customer')
        # The undone sale's registration is kept.
        self.assertEqual(self.registration.state, 'unregistered')

        # Status shows only the new sale's registrations.
        _, body = self._post('/elegomotors/warranty/status', {'chassisNumber': self.lot.name})
        self.assertEqual([r['status'] for r in body['registrations']], ['active'])
        self.assertEqual(len(body['registrations']), 1)

        # Registered again: a second register is refused again.
        _, body = self._post('/elegomotors/warranty/register', self._register_body())
        self.assertEqual(body, {'error': 'already_registered'})

        # And the new sale can be unregistered in turn.
        _, body = self._unregister(invoiceNumber='RI-U-2')
        self.assertNotIn('error', body)
        self.assertEqual(fresh.state, 'unregistered')

    def test_reregistration_still_validates(self):
        self._unregister()
        _, body = self._post('/elegomotors/warranty/register', self._register_body(dealerCode='NOPE-0'))
        self.assertEqual(body, {'error': 'invalid_dealer_code'})
        status, body = self._post('/elegomotors/warranty/register', self._register_body(customerName=''))
        self.assertEqual(status, 400)
        self.assertEqual(body, {'error': 'missing_fields', 'fields': ['customerName']})
