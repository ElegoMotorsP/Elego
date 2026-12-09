# -*- coding: utf-8 -*-
"""Global Production Scan model codes: ELEGO10 / ELEGO21 are extra printed-
label codes for Elego 1.0 / 2.1 (prefixes EL10 / EL21), alongside the
prefixes themselves."""
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestGlobalScanModelCodes(TransactionCase):

    def _bike(self, prefix, name):
        Template = self.env['product.template']
        # A database copied from production already has these models.
        existing = Template.search([('x_is_ego_bike', '=', True), ('x_serial_prefix', '=', prefix)], limit=1)
        return existing or Template.create({
            'name': name, 'type': 'consu', 'is_storable': True,
            'x_is_ego_bike': True, 'x_serial_prefix': prefix,
        })

    def test_elego_codes_and_prefixes_both_scan(self):
        wizard = self.env['elegomotors.global.scan.wizard']
        elego_10 = self._bike('EL10', 'ZZ Test Elego 1.0')
        elego_21 = self._bike('EL21', 'ZZ Test Elego 2.1')
        for code, tmpl in (('ELEGO10', elego_10), ('elego-10', elego_10), ('EL10', elego_10),
                           ('ELEGO21', elego_21), ('EL21', elego_21)):
            self.assertEqual(wizard._resolve_model_code(code), tmpl, code)

    def test_existing_codes_unchanged(self):
        wizard = self.env['elegomotors.global.scan.wizard']
        elego_20p = self.env.ref('elegomotors_setup.tmpl_elego_20p', raise_if_not_found=False)
        if elego_20p:
            self.assertEqual(wizard._resolve_model_code('ELEGO20'), elego_20p)
        self.assertIsNone(wizard._resolve_model_code('ELEGO99ZZ'))

    def test_new_codes_listed_in_the_error_hint(self):
        self._bike('EL10', 'ZZ Test Elego 1.0')
        self._bike('EL21', 'ZZ Test Elego 2.1')
        text = self.env['elegomotors.global.scan.wizard']._valid_model_codes_text()
        self.assertIn('ELEGO10', text)
        self.assertIn('ELEGO21', text)
