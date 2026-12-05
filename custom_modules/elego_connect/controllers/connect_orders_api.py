# -*- coding: utf-8 -*-
"""Dealer-PO → Odoo Sales Order sync — called by Elego Connect API's
OrdersService once an HQ-approved PO needs to land in Odoo
(docs/07-module-dealer-catalogue-po-payments.md §7.5 in the app's own
design repo). Reuses the existing elegomotors.connect.api.client
credential — no new credential needed for this.
"""
from datetime import date

from odoo import http
from odoo.http import request

from .connect_auth import _json_response, _parse_json_body, log_connect_call, require_connect_bearer_token


def _like_literal(text):
    """`text` for an =ilike domain, matched literally (no % / _ wildcards)."""
    return text.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_')


def connect_decision_user(body):
    """The Odoo user an approval or rejection requested from Elego Connect is
    recorded as (E2E-1205 D15: the chatter said "Public user", the identity
    of these token-authenticated routes). Connect sends the person's login
    (their email) as `actorLogin`: an internal Odoo user with that login (or
    email) is used, so "Accounts approval recorded by ..." names them.
    Anyone without an Odoo account is recorded as the system user (OdooBot);
    the "(Requested via Elego Connect by ...)" note still names them."""
    login = (body.get('actorLogin') or '').strip()
    Users = request.env['res.users'].sudo()
    if login:
        pattern = _like_literal(login)
        user = Users.search([
            ('share', '=', False),
            '|', ('login', '=ilike', pattern), ('email', '=ilike', pattern),
        ], limit=1)
        if user:
            return user
    return request.env.ref('base.user_root')


class ConnectOrdersApiController(http.Controller):

    @http.route(
        '/elegomotors/connect/orders/confirm', type='http', auth='public',
        methods=['POST'], csrf=False,
    )
    def confirm_order(self, **kwargs):
        client, error_response = require_connect_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        po_number = (body.get('poNumber') or '').strip()
        odoo_partner_id = body.get('odooPartnerId')
        lines = body.get('lines') or []
        missing = [
            name for name, val in [
                ('poNumber', po_number), ('odooPartnerId', odoo_partner_id), ('lines', lines),
            ] if not val
        ]
        if missing:
            log_connect_call(client.client_id, 'orders/confirm', po_number, 'missing_fields')
            return _json_response({'error': 'missing_fields', 'fields': missing}, status=400)

        promised_date = None
        raw_promised = body.get('promisedDate')
        if raw_promised:
            try:
                # 'YYYY-MM-DD'; a full ISO datetime is accepted and cut to its date.
                promised_date = date.fromisoformat(str(raw_promised)[:10])
            except ValueError:
                log_connect_call(client.client_id, 'orders/confirm', po_number, 'invalid_promised_date')
                return _json_response({'error': 'invalid_promised_date',
                                       'message': 'promisedDate must be YYYY-MM-DD'}, status=400)

        partner = request.env['res.partner'].sudo().browse(int(odoo_partner_id))
        if not partner.exists():
            log_connect_call(client.client_id, 'orders/confirm', po_number, 'odoo_partner_not_found')
            return _json_response({'error': 'odoo_partner_not_found'})

        try:
            order, created = request.env['sale.order'].sudo().create_from_connect_po({
                'poNumber': po_number,
                'odooPartnerId': int(odoo_partner_id),
                'deliveryAddress': body.get('deliveryAddress'),
                'remarks': body.get('remarks'),
                'promisedDate': promised_date,
                'lines': lines,
            })
        except Exception as e:  # noqa: BLE001 — surfaced to the caller, not swallowed
            log_connect_call(client.client_id, 'orders/confirm', po_number, f'error: {e}')
            return _json_response({'error': 'sales_order_creation_failed', 'message': str(e)}, status=500)

        log_connect_call(
            client.client_id, 'orders/confirm', po_number,
            f'{"created" if created else "already existed"} SO #{order.id} ({order.name})',
        )
        payload = order.connect_status_payload()
        payload['created'] = created
        return _json_response(payload)

    @http.route(
        '/elegomotors/connect/orders/<int:odoo_sale_order_id>/approve', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def approve_order(self, odoo_sale_order_id, **kwargs):
        """Records the Accounts or MD approval on the Sales Order - the click
        Rajshri / Manohar otherwise make inside Odoo."""
        client, error_response = require_connect_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        approver = (body.get('approver') or '').strip()
        if approver not in ('accounts', 'md'):
            return _json_response({'error': 'missing_or_invalid_fields', 'fields': ['approver']}, status=400)

        order = request.env['sale.order'].sudo().browse(odoo_sale_order_id)
        if not order.exists():
            log_connect_call(client.client_id, 'orders/approve', str(odoo_sale_order_id), 'order_not_found')
            return _json_response({'error': 'order_not_found'})

        error = order.with_user(connect_decision_user(body)).connect_record_decision(
            'approve', approver=approver, actor_label=(body.get('actorLabel') or '').strip(),
        )
        if error:
            log_connect_call(client.client_id, 'orders/approve', order.name, error)
            return _json_response({'error': error})

        log_connect_call(client.client_id, 'orders/approve', order.name, f'{approver} approved')
        return _json_response(order.connect_status_payload())

    @http.route(
        '/elegomotors/connect/orders/<int:odoo_sale_order_id>/reject', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def reject_order(self, odoo_sale_order_id, **kwargs):
        client, error_response = require_connect_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        reason = (body.get('reason') or '').strip()
        if not reason:
            return _json_response({'error': 'missing_or_invalid_fields', 'fields': ['reason']}, status=400)

        order = request.env['sale.order'].sudo().browse(odoo_sale_order_id)
        if not order.exists():
            log_connect_call(client.client_id, 'orders/reject', str(odoo_sale_order_id), 'order_not_found')
            return _json_response({'error': 'order_not_found'})

        error = order.with_user(connect_decision_user(body)).connect_record_decision(
            'reject', reason=reason, actor_label=(body.get('actorLabel') or '').strip(),
        )
        if error:
            log_connect_call(client.client_id, 'orders/reject', order.name, error)
            return _json_response({'error': error})

        log_connect_call(client.client_id, 'orders/reject', order.name, 'rejected')
        return _json_response(order.connect_status_payload())

    @http.route(
        '/elegomotors/connect/orders/<int:odoo_sale_order_id>/status', type='http',
        auth='public', methods=['GET'], csrf=False,
    )
    def order_status(self, odoo_sale_order_id, **kwargs):
        client, error_response = require_connect_bearer_token()
        if error_response:
            return error_response

        order = request.env['sale.order'].sudo().browse(odoo_sale_order_id)
        if not order.exists():
            log_connect_call(client.client_id, 'orders/status', str(odoo_sale_order_id), 'order_not_found')
            return _json_response({'error': 'order_not_found'})

        log_connect_call(client.client_id, 'orders/status', order.name, order.state)
        return _json_response(order.connect_status_payload())
