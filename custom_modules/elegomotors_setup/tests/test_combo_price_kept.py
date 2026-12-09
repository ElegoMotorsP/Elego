"""Add Bike Combo: the agreed combo price survives a quantity edit.

Odoo 18 recomputes an uninvoiced line's unit price whenever its product or
quantity changes, unless the price counts as set by hand (price_unit differs
from technical_price_unit). The wizard used to pass only price_unit, so the
combo price counted as Odoo's own and editing the quantity reset the bike to
its list price (and the ₹0 pack/charger to their own prices).
"""
from odoo import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged

LIST_BIKE = 25000.00
LIST_PACK = 9000.00
LIST_CHARGER = 2000.00
COMBO_INCL_GST = 42000.00
COMBO_EX_GST = 40000.00


@tagged('post_install', '-at_install')
class TestComboPriceKept(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        colour = env['product.attribute'].search([('name', '=', 'Color')], limit=1) or \
            env['product.attribute'].create({'name': 'Color', 'create_variant': 'always'})
        cls.red_value = env['product.attribute.value'].create(
            {'name': 'ZZ CP Red', 'attribute_id': colour.id})
        cls.gst = env['account.tax'].create({
            'name': 'ZZ CP GST 5%', 'amount': 5.0, 'amount_type': 'percent', 'type_tax_use': 'sale',
        })
        cls.bike_tmpl = env['product.template'].create({
            'name': 'ZZ CP Test Bike', 'type': 'consu', 'x_is_ego_bike': True,
            'x_serial_prefix': 'ZZCP', 'sale_ok': True, 'invoice_policy': 'delivery',
            'list_price': LIST_BIKE, 'taxes_id': [Command.set(cls.gst.ids)],
            'attribute_line_ids': [Command.create({
                'attribute_id': colour.id, 'value_ids': [Command.set(cls.red_value.ids)],
            })],
        })
        cls.bike = cls.bike_tmpl.product_variant_ids[:1]
        cls.pack_tmpl = env['product.template'].create({
            'name': 'ZZ CP Battery Pack 60V32Ah', 'type': 'consu', 'sale_ok': True,
            'list_price': LIST_PACK,
        })
        cls.pack = cls.pack_tmpl.product_variant_ids[:1]
        cls.charger = env['product.product'].create({
            'name': 'ZZ CP Charger 60V', 'type': 'consu', 'sale_ok': True,
            'list_price': LIST_CHARGER,
        })
        env['elegomotors.combo.price'].create({
            'bike_tmpl_id': cls.bike_tmpl.id, 'battery_tmpl_id': cls.pack_tmpl.id,
            'price_incl_gst': COMBO_INCL_GST,
        })
        cls.dealer = env['res.partner'].create({'name': 'ZZ CP Test Dealer'})

    # -- helpers ----------------------------------------------------------

    def _quotation(self, qty=1):
        order = self.env['sale.order'].create({
            'partner_id': self.dealer.id, 'x_actual_salesperson': 'priyanka_sutar',
        })
        self.env['elegomotors.bike.combo.wizard'].create({
            'order_id': order.id, 'bike_tmpl_id': self.bike_tmpl.id,
            'color_value_id': self.red_value.id, 'battery_tmpl_id': self.pack_tmpl.id,
            'charger_product_id': self.charger.id, 'qty': qty,
        }).action_add_combo()
        return order

    def _lines(self, order):
        bike = order.order_line.filtered(lambda l: l.product_id == self.bike)
        pack = order.order_line.filtered(lambda l: l.product_id == self.pack)
        charger = order.order_line.filtered(lambda l: l.product_id == self.charger)
        return bike, pack, charger

    def _assert_agreed(self, order, qty):
        bike, pack, charger = self._lines(order)
        self.assertEqual(bike.product_uom_qty, qty)
        self.assertAlmostEqual(bike.price_unit, COMBO_EX_GST, places=2)
        self.assertAlmostEqual(pack.price_unit, 0.0, places=2)
        self.assertAlmostEqual(charger.price_unit, 0.0, places=2)
        self.assertFalse(pack.tax_id)
        self.assertFalse(charger.tax_id)

    def _confirm(self, order):
        order.action_confirm()
        if order.pending_approval:
            order.action_approve_accounts()
        self.assertEqual(order.state, 'sale')

    # -- the wizard ---------------------------------------------------------

    def test_wizard_marks_the_agreed_prices_as_set_by_hand(self):
        order = self._quotation()
        bike, pack, charger = self._lines(order)
        self._assert_agreed(order, 1)
        self.assertAlmostEqual(bike.technical_price_unit, LIST_BIKE, places=2)
        self.assertAlmostEqual(pack.technical_price_unit, LIST_PACK, places=2)
        self.assertAlmostEqual(charger.technical_price_unit, LIST_CHARGER, places=2)

    def test_quotation_quantity_edit_keeps_the_combo_price(self):
        order = self._quotation()
        for qty in (2, 5, 1):
            for line in order.order_line:
                line.write({'product_uom_qty': qty})
            self._assert_agreed(order, qty)
        self.assertAlmostEqual(order.amount_untaxed, COMBO_EX_GST, places=2)

    def test_quantity_edit_in_the_form_keeps_the_combo_price(self):
        order = self._quotation()
        with Form(order) as form:
            for index in range(len(order.order_line)):
                with form.order_line.edit(index) as line:
                    line.product_uom_qty = 3
        self._assert_agreed(order, 3)
        self.assertAlmostEqual(order.amount_untaxed, 3 * COMBO_EX_GST, places=2)

    def test_confirmed_unlocked_order_quantity_edit_keeps_the_combo_price(self):
        order = self._quotation(qty=2)
        self._confirm(order)
        if order.locked:
            order.action_unlock()
        for line in order.order_line:
            line.write({'product_uom_qty': 3})
        self._assert_agreed(order, 3)

    # -- existing lines (the 18.0.177 upgrade step) -------------------------

    def _old_style_order(self, qty=1):
        """A combo order as the wizard made it before 18.0.177."""
        order = self.env['sale.order'].create({
            'partner_id': self.dealer.id, 'x_actual_salesperson': 'priyanka_sutar',
            'order_line': [
                Command.create({'product_id': self.bike.id, 'product_uom_qty': qty,
                                'price_unit': COMBO_EX_GST}),
                Command.create({'product_id': self.pack.id, 'product_uom_qty': qty,
                                'price_unit': 0.0, 'tax_id': [Command.clear()],
                                'x_is_combo_item': True}),
                Command.create({'product_id': self.charger.id, 'product_uom_qty': qty,
                                'price_unit': 0.0, 'tax_id': [Command.clear()],
                                'x_is_combo_item': True}),
            ],
        })
        return order

    def test_old_lines_lost_their_price_on_a_quantity_edit(self):
        order = self._old_style_order()
        bike, pack, charger = self._lines(order)
        bike.write({'product_uom_qty': 2})
        pack.write({'product_uom_qty': 2})
        self.assertAlmostEqual(bike.price_unit, LIST_BIKE, places=2,
                               msg='precondition: the issue the upgrade step fixes')
        self.assertAlmostEqual(pack.price_unit, LIST_PACK, places=2)

    def test_upgrade_step_protects_open_lines_and_changes_nothing_else(self):
        quotation = self._old_style_order()
        confirmed = self._old_style_order(qty=2)
        self._confirm(confirmed)
        cancelled = self._old_style_order()
        cancelled._action_cancel()
        at_list = self.env['sale.order'].create({
            'partner_id': self.dealer.id, 'x_actual_salesperson': 'priyanka_sutar',
            'order_line': [Command.create({'product_id': self.bike.id, 'product_uom_qty': 1})],
        })
        orders = quotation | confirmed | cancelled | at_list
        before = {l.id: (l.price_unit, l.discount, l.product_uom_qty, l.tax_id.ids)
                  for l in orders.order_line}
        totals = {o.id: o.amount_total for o in orders}

        fixed = self.env['sale.order.line']._ego_protect_agreed_prices()

        protected = (quotation | confirmed).order_line
        self.assertEqual(set(protected.ids) - set(fixed), set(),
                         'every open combo line is protected')
        self.assertFalse(set(cancelled.order_line.ids) & set(fixed), 'cancelled orders untouched')
        self.assertFalse(set(at_list.order_line.ids) & set(fixed), 'list-priced line untouched')
        for line in orders.order_line:
            self.assertEqual(before[line.id],
                             (line.price_unit, line.discount, line.product_uom_qty, line.tax_id.ids))
        self.assertEqual(totals, {o.id: o.amount_total for o in orders})

        for line in quotation.order_line:
            line.write({'product_uom_qty': 4})
        self._assert_agreed(quotation, 4)
        if confirmed.locked:
            confirmed.action_unlock()
        for line in confirmed.order_line:
            line.write({'product_uom_qty': 3})
        self._assert_agreed(confirmed, 3)

        self.assertEqual(self.env['sale.order.line']._ego_protect_agreed_prices(), [],
                         'running it again changes nothing')
