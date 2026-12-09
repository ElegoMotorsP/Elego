# -*- coding: utf-8 -*-
"""VINs on dealer deliveries (v18.0.1.4.1): the lots an order's done
deliveries took to the dealer (deliveredSerials, returned lots left out), and
who a lot was delivered to (resolve-chassis deliveredTo).

    odoo-bin -d <throwaway db> -u elego_connect --test-enable \
        --test-tags /elego_connect:TestConnectDeliveredSerials --stop-after-init
"""
import json

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestConnectDeliveredSerials(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.stock = env.ref('stock.stock_location_stock')
        cls.customers = env.ref('stock.stock_location_customers')
        cls.bike = env['product.product'].create({
            'name': 'Delivered Serials Bike', 'is_storable': True, 'tracking': 'serial',
        })
        cls.lot_a, cls.lot_b, cls.lot_c = env['stock.lot'].create([
            {'name': f'DSB-2612-000{n}', 'product_id': cls.bike.id} for n in (1, 2, 3)
        ])
        for lot in (cls.lot_a, cls.lot_b, cls.lot_c):
            env['stock.quant']._update_available_quantity(cls.bike, cls.stock, 1, lot_id=lot)
        cls.dealer1 = env['res.partner'].create({'name': 'DS Dealer One', 'is_company': True, 'x_dealer_code': 'DS-D1'})
        cls.dealer1_address = env['res.partner'].create({
            'name': 'DS Dealer One godown', 'type': 'delivery', 'parent_id': cls.dealer1.id,
        })
        cls.dealer2 = env['res.partner'].create({'name': 'DS Dealer Two', 'is_company': True, 'x_dealer_code': 'DS-D2'})

    def _done_picking(self, partner, lots, src, dest, type_xmlid):
        """A validated picking moving one unit of each lot from src to dest."""
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.env.ref(type_xmlid).id,
            'partner_id': partner.id,
            'location_id': src.id,
            'location_dest_id': dest.id,
        })
        move = self.env['stock.move'].create({
            'name': self.bike.name,
            'picking_id': picking.id,
            'product_id': self.bike.id,
            'product_uom': self.bike.uom_id.id,
            'product_uom_qty': len(lots),
            'location_id': src.id,
            'location_dest_id': dest.id,
        })
        move._action_confirm()
        move.move_line_ids.unlink()
        for lot in lots:
            self.env['stock.move.line'].create({
                'move_id': move.id,
                'picking_id': picking.id,
                'product_id': self.bike.id,
                'product_uom_id': self.bike.uom_id.id,
                'lot_id': lot.id,
                'quantity': 1,
                'location_id': src.id,
                'location_dest_id': dest.id,
            })
        move.picked = True
        picking.sudo()._action_done()
        self.assertEqual(picking.state, 'done')
        return picking

    def test_delivered_returned_and_delivered_elsewhere(self):
        SaleOrder = self.env['sale.order']
        out1 = self._done_picking(self.dealer1_address, self.lot_a | self.lot_b,
                                  self.stock, self.customers, 'stock.picking_type_out')
        ret = self._done_picking(self.dealer1_address, self.lot_b,
                                 self.customers, self.stock, 'stock.picking_type_in')

        # Exactly what the status endpoint sends: B came back, so only A.
        serials = json.loads(json.dumps(SaleOrder._connect_delivered_serials(out1 | ret)))
        self.assertEqual(len(serials), 1)
        [a] = serials
        self.assertEqual(
            {k: a[k] for k in ('odooProductId', 'lotName', 'serial', 'pickingName')},
            {'odooProductId': self.bike.id, 'lotName': 'DSB-2612-0001',
             'serial': 'DSB-2612-0001', 'pickingName': out1.name},
        )
        self.assertTrue(a['dateDone'].endswith('Z'))

        # Who each bike is with: the dealer company (not its delivery address),
        # nobody after a return, nobody when never delivered.
        delivered = self.lot_a.connect_delivered_to()
        self.assertEqual(
            {k: delivered[k] for k in ('partnerId', 'dealerCode', 'pickingName')},
            {'partnerId': self.dealer1.id, 'dealerCode': 'DS-D1', 'pickingName': out1.name},
        )
        self.assertIsNone(self.lot_b.connect_delivered_to())
        self.assertIsNone(self.lot_c.connect_delivered_to())

        # B delivered again, to another dealer: it is that dealer's now, and
        # still not on the first order's delivered serials.
        out2 = self._done_picking(self.dealer2, self.lot_b, self.stock, self.customers, 'stock.picking_type_out')
        self.assertEqual(self.lot_b.connect_delivered_to()['dealerCode'], 'DS-D2')
        self.assertEqual([s['lotName'] for s in SaleOrder._connect_delivered_serials(out1 | ret)], ['DSB-2612-0001'])
        self.assertEqual([s['lotName'] for s in SaleOrder._connect_delivered_serials(out2)], ['DSB-2612-0002'])
