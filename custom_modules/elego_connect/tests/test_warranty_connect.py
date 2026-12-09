# -*- coding: utf-8 -*-
"""Warranty claims filed through Elego Connect (E2E-1205 AS-03, AS-04, AS-15, G20).

    odoo-bin -d <throwaway db> -u elego_connect --test-enable \
        --test-tags /elego_connect:TestWarrantyClaimFlow,/elego_connect:TestWarrantyClaimApi --stop-after-init
"""
import json
from datetime import date

from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, tagged


def _setup_bike(env, tag):
    product = env['product.product'].create({
        'name': f'Warranty Test Bike {tag}',
        'is_storable': True,
        'tracking': 'serial',
    })
    lot = env['stock.lot'].create({
        'name': f'WT{tag}-2612-0001',
        'product_id': product.id,
        'x_chassis_serial': f'FRAME{tag}TG077643',
    })
    seller = env['res.partner'].create({'name': f'Selling Dealer {tag}', 'x_dealer_code': f'WTS{tag}'})
    filer = env['res.partner'].create({'name': f'Filing Dealer {tag}', 'x_dealer_code': f'WTF{tag}'})
    registration = env['elegomotors.warranty.registration'].create({
        'bike_lot_id': lot.id,
        'component': 'motor',
        'dealer_id': seller.id,
        'customer_name': 'Test Customer',
        'customer_mobile': '9000000001',
        'chassis_number': lot.name,
        'invoice_number': f'RI-{tag}',
        'invoice_date': date(2026, 12, 1),
        'start_date': date(2026, 12, 1),
        'duration_months': 12,
        'state': 'active',
    })
    return lot, seller, filer, registration


@tagged('post_install', '-at_install')
class TestWarrantyClaimFlow(TransactionCase):
    """The two dealer steps after dispatch work in either order (AS-03)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lot, cls.seller, cls.filer, cls.registration = _setup_bike(cls.env, 'F')

    def _dispatched_claim(self, **vals):
        claim = self.env['elegomotors.warranty.claim'].create({
            'registration_id': self.registration.id,
            'faulty_part_name': 'motor',
            'reason': 'Motor noise',
            'claim_type': 'replace',
            'repair_location': 'sent_to_hq',
            'state': 'approved',
            **vals,
        })
        claim.action_mark_dispatched({'item': 'Motor', 'transporter': 'VRL'})
        return claim

    def test_receipt_then_failed_part(self):
        claim = self._dispatched_claim()
        claim.action_confirm_delivery()
        self.assertEqual(claim.state, 'delivered_confirmed')
        claim.action_record_failed_part_action('return', None)
        self.assertEqual(claim.state, 'failed_part_returned_scrapped')
        self.assertEqual(claim.failed_part_action, 'return')

    def test_failed_part_then_receipt(self):
        claim = self._dispatched_claim()
        claim.action_record_failed_part_action('scrap', None)
        # Not closed yet: the replacement has not been confirmed.
        self.assertEqual(claim.state, 'dispatched')
        claim.action_confirm_delivery()
        self.assertEqual(claim.state, 'failed_part_returned_scrapped')
        self.assertTrue(claim.delivery_confirmed_date)

    def test_retries_are_no_ops(self):
        claim = self._dispatched_claim()
        claim.action_confirm_delivery()
        claim.action_confirm_delivery()
        claim.action_record_failed_part_action('return', None)
        claim.action_record_failed_part_action('return', None)
        self.assertEqual(claim.state, 'failed_part_returned_scrapped')

    def test_retained_part_can_be_returned_later_but_return_is_final(self):
        claim = self._dispatched_claim()
        claim.action_confirm_delivery()
        claim.action_record_failed_part_action('retain', None)
        self.assertEqual(claim.state, 'failed_part_returned_scrapped')
        claim.action_record_failed_part_action('return', None)
        self.assertEqual(claim.failed_part_action, 'return')
        with self.assertRaises(UserError):
            claim.action_record_failed_part_action('scrap', None)

    def test_legacy_claim_closed_before_receipt_can_still_confirm(self):
        # Recorded under the old rule: failed part first jumped straight to the last state.
        claim = self._dispatched_claim()
        claim.write({'failed_part_action': 'scrap', 'state': 'failed_part_returned_scrapped'})
        claim.action_confirm_delivery()
        self.assertEqual(claim.state, 'failed_part_returned_scrapped')
        self.assertTrue(claim.delivery_confirmed_date)

    def test_not_before_dispatch(self):
        claim = self.env['elegomotors.warranty.claim'].create({
            'registration_id': self.registration.id,
            'faulty_part_name': 'motor',
            'reason': 'Motor noise',
            'claim_type': 'replace',
            'repair_location': 'sent_to_hq',
            'state': 'approved',
        })
        with self.assertRaises(UserError):
            claim.action_confirm_delivery()
        with self.assertRaises(UserError):
            claim.action_record_failed_part_action('return', None)

    def test_dealer_is_the_filing_dealer(self):
        claim = self._dispatched_claim(filing_dealer_id=self.filer.id)
        self.assertEqual(claim.dealer_id, self.filer)
        self.assertEqual(claim.selling_dealer_id, self.seller)
        legacy = self._dispatched_claim()
        self.assertEqual(legacy.dealer_id, self.seller)


@tagged('post_install', '-at_install')
class TestWarrantyClaimApi(HttpCase):
    """POST /elegomotors/warranty/claims with the filing dealer (AS-04, G20) and
    resolve-chassis ignoring case (AS-15)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lot, cls.seller, cls.filer, cls.registration = _setup_bike(cls.env, 'A')
        client = cls.env['elegomotors.warranty.api.client'].create({'name': 'Test client'})
        client.write({'client_id': 'wty_test_connect'})
        cls.token = cls.env['elegomotors.warranty.api.client'].issue_token(client.client_id)[0]

    def _post(self, path, body):
        response = self.url_open(
            path,
            data=json.dumps(body),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {self.token}'},
        )
        return response.status_code, response.json()

    def _claim_body(self, **over):
        return {
            'chassisNumber': self.lot.name,
            'component': 'motor',
            'claimType': 'replace',
            'repairLocation': 'sent_to_hq',
            'reason': 'Motor noise',
            'dealerCode': self.filer.x_dealer_code,
            **over,
        }

    def test_claim_is_filed_under_the_filing_dealer_and_is_idempotent(self):
        status, first = self._post('/elegomotors/warranty/claims', self._claim_body())
        self.assertEqual(status, 200)
        claim = self.env['elegomotors.warranty.claim'].search([('claim_number', '=', first['claimNumber'])])
        self.assertEqual(claim.dealer_id, self.filer)
        self.assertEqual(claim.selling_dealer_id, self.seller)

        status, again = self._post('/elegomotors/warranty/claims', self._claim_body())
        self.assertEqual(again['claimNumber'], first['claimNumber'])
        self.assertTrue(again['duplicate'])
        self.assertEqual(
            self.env['elegomotors.warranty.claim'].search_count([('registration_id', '=', self.registration.id)]), 1,
        )

        # Once that claim is finished, a new one is a new claim.
        claim.write({'state': 'rejected'})
        status, fresh = self._post('/elegomotors/warranty/claims', self._claim_body())
        self.assertNotEqual(fresh['claimNumber'], first['claimNumber'])

    def test_unknown_filing_dealer_is_refused(self):
        status, body = self._post('/elegomotors/warranty/claims', self._claim_body(dealerCode='NOPE-0'))
        self.assertEqual(body, {'error': 'invalid_dealer_code'})

    def test_resolve_chassis_ignores_case(self):
        _, by_lot = self._post('/elegomotors/warranty/resolve-chassis', {'chassisNumber': self.lot.name.lower()})
        # deliveredTo (18.0.1.4.1): null - this bike was never delivered.
        self.assertEqual(by_lot, {'chassisNumber': self.lot.name, 'deliveredTo': None})
        _, by_frame = self._post('/elegomotors/warranty/resolve-chassis', {'chassisNumber': self.lot.x_chassis_serial.lower()})
        self.assertEqual(by_frame, {'chassisNumber': self.lot.name, 'deliveredTo': None})

    def test_status_read_reports_the_dealer_steps(self):
        _, filed = self._post('/elegomotors/warranty/claims', self._claim_body())
        claim = self.env['elegomotors.warranty.claim'].search([('claim_number', '=', filed['claimNumber'])])
        claim.write({'state': 'approved'})
        claim.action_mark_dispatched({'item': 'Motor'})
        claim.action_record_failed_part_action('return', None)
        response = self.url_open(
            f'/elegomotors/warranty/claims/{claim.claim_number}',
            headers={'Authorization': f'Bearer {self.token}'},
        )
        body = response.json()
        self.assertEqual(body['status'], 'dispatched')
        self.assertFalse(body['deliveryConfirmed'])
        self.assertEqual(body['failedPartAction'], 'return')
        self.assertEqual(body['dealerCode'], self.filer.x_dealer_code)
        self.assertEqual(body['sellingDealerCode'], self.seller.x_dealer_code)
