{
    'name': 'Elego Connect',
    'version': '18.0.1.4.1',
    'category': 'Manufacturing',
    'summary': 'API integration layer for the Elego Connect app (Dealer/Customer/HQ)',
    'description': """
        Odoo-side integration for Elego Connect — the single Dealer/Customer/
        Elego HQ app (separate repo). Depends on elegomotors_setup for the
        dealer (res.partner.x_dealer_code), stock (stock.lot serials), and
        warranty (elegomotors.warranty.*) data it builds on.

        - A single shared, scoped API credential (elegomotors.connect.api.client)
          for everything Elego Connect writes to Odoo, separate from the
          existing Finance and Warranty API clients (each stays scoped to its
          own integration partner).
        - POST /elegomotors/connect/token — issues a bearer token for that
          credential (same stateless HMAC design as the Warranty/Finance APIs).
        - POST /elegomotors/connect/dealers — creates/updates the res.partner
          dealer contact when Elego HQ approves a new dealer registration in
          Elego Connect. Idempotent on x_dealer_code.
        - Extends elegomotors.warranty.claim with the additional status states
          and dispatch/failed-part-action fields the Elego Connect app's
          warranty screens need (docs/09-module-warranty.md in the app's own
          design repo), plus the two new endpoints that drive them — added by
          subclassing the existing WarrantyApiController rather than editing
          elegomotors_setup's warranty_api.py directly.
        - POST /elegomotors/connect/orders/confirm — creates + confirms a
          Sales Order for an HQ-approved dealer PO (docs/07 §7.5). Lands in
          the same Rajshri/Manohar approval queue as every other sale — does
          not bypass it. Idempotent on client_order_ref (the PO number).
          GET /elegomotors/connect/orders/<id>/status returns live SO state
          + linked invoices. Adds a 4th "Elego Connect (Dealer Orders)"
          value to sale.order's existing x_actual_salesperson field so
          these are distinguishable from the 3 real salespeople's retail
          orders in reports.
        - GET /elegomotors/connect/invoices/<id>/pdf — downloads the real
          "ElegoMotors Tax Invoice" QWeb report (elegomotors_setup) for a
          posted invoice, same pattern as the existing warranty
          certificate download.
        - GET /elegomotors/connect/delivery-estimates and
          POST /elegomotors/connect/delivery-estimates/quote — estimated
          delivery date per bike model for the dealer PO builder, from FG
          stock, approved backlog, open MOs, trailing production rate, BoM
          material and open PO receipt dates (doc/delivery-estimate-api-plan.md
          in the ERP repo). Optional debug trace behind a system parameter.
        - v18.0.1.4.0 (dealer books, one purchase bill per posted Elego
          invoice): the order status payload adds the SO's invoiceStatus and,
          per invoice / credit note, moveType, reversedMoveId, amountUntaxed,
          amountTax and its product lines (also credit notes that reverse
          one of the order's invoices without being linked to its lines).
          POST /elegomotors/warranty/unregister marks a bike's warranty
          unregistered when its sale is returned or cancelled (who / when /
          why kept, nothing deleted); the bike can then be registered again,
          and /warranty/status shows only the current sale's registrations.
        - v18.0.1.4.1 (VINs on dealer deliveries) - additive: the order status
          payload adds deliveredSerials [{odooProductId, lotName, serial,
          pickingName, dateDone}] - the lots its done deliveries took to the
          customer and that no return brought back - and
          /elegomotors/warranty/resolve-chassis adds deliveredTo
          {partnerId, dealerCode, pickingName, dateDone} (null when the bike
          is not with a customer), so Connect credits dealer stock per VIN and
          refuses a sale of a VIN delivered to someone else.
    """,
    'author': 'ElegoMotors',
    'depends': ['elegomotors_setup'],
    'data': [
        'security/ir.model.access.csv',
        'views/connect_api_client_views.xml',
        'views/connect_menu.xml',
        'views/delivery_estimate_views.xml',
        'views/warranty_claim_views.xml',
        'views/warranty_registration_views.xml',
    ],
    'installable': True,
    'application': False,
    'auto_install': False,
    'license': 'LGPL-3',
}
