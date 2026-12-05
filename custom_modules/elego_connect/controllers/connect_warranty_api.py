# -*- coding: utf-8 -*-
"""New warranty endpoints Elego Connect needs (docs/09-module-warranty.md
§9.2 in the app's own design repo) — dispatch tracking, failed-part
disposition, and chassis-number resolution. Added here rather than editing
elegomotors_setup/controllers/warranty_api.py directly, so that already-
shipped file stays untouched; this reuses its exact bearer-token helpers
(same elegomotors.warranty.api.client credential — no new credential needed
for these, since they're just filling out the existing Warranty API's own
surface, not a new integration).
"""
from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.elegomotors_setup.controllers.warranty_api import (
    WarrantyApiController,
    _json_response,
    _parse_json_body,
    _require_bearer_token,
    _log,
)

# A claim in one of these is finished; a new claim on the same part is a new claim.
CLOSED_CLAIM_STATES = (
    'completed', 'rejected', 'cancelled', 'closed', 'failed_part_returned_scrapped',
)


def _ilike_exact(value):
    """An `=ilike` pattern matching `value` exactly, whatever the case."""
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def find_lot(env, identifier):
    """The stock.lot a dealer/customer means by `identifier`: its lot name or its
    frame chassis (x_chassis_serial), exact first, then ignoring case (AS-15)."""
    Lot = env['stock.lot'].sudo()
    for field in ('name', 'x_chassis_serial'):
        lot = Lot.search([(field, '=', identifier)], limit=1)
        if lot:
            return lot
    pattern = _ilike_exact(identifier)
    for field in ('name', 'x_chassis_serial'):
        lot = Lot.search([(field, '=ilike', pattern)], limit=1)
        if lot:
            return lot
    return Lot


class ConnectWarrantyApiExtension(http.Controller):

    # elegomotors_setup's register/status/claims/certificate all key
    # "chassis number" off stock.lot.name — an internal auto-generated
    # bike serial (e.g. "EGO-S1-2503-0001"), NOT x_chassis_serial, the
    # field literally labeled "Chassis No. (Frame Plate)" that a dealer/
    # customer actually reads off the bike and types in (bike_traceability.py
    # uses x_chassis_serial for exactly that reason). Found live 2026-09-01:
    # a real VIN a dealer typed in correctly returned invalid_chassis_number
    # because it was being matched against the wrong field. Rather than
    # change what elegomotors_setup stores/searches (real risk to whatever
    # already depends on chassis_number = lot.name — BFL finance validation,
    # existing registrations, reports), this resolves either identifier to
    # the canonical lot.name *before* any existing endpoint ever sees it —
    # every one of them keeps working exactly as before, on the identifier
    # they've always expected.
    @http.route(
        '/elegomotors/warranty/resolve-chassis', type='http', auth='public',
        methods=['POST'], csrf=False,
    )
    def resolve_chassis(self, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        identifier = (body.get('chassisNumber') or '').strip()
        if not identifier:
            return _json_response({'error': 'chassisNumber is required'}, status=400)

        lot = find_lot(request.env, identifier)
        if not lot:
            _log(client.client_id, 'resolve-chassis', identifier, 'not_found')
            return _json_response({'error': 'not_found'})

        _log(client.client_id, 'resolve-chassis', identifier, lot.name)
        return _json_response({'chassisNumber': lot.name})

    @http.route(
        '/elegomotors/warranty/claims/<string:claim_number>/dispatch', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def dispatch_claim(self, claim_number, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        claim = request.env['elegomotors.warranty.claim'].sudo().search(
            [('claim_number', '=', claim_number)], limit=1
        )
        if not claim:
            _log(client.client_id, 'claims/dispatch', '', 'claim_not_found')
            return _json_response({'error': 'claim_not_found'})

        try:
            claim.action_mark_dispatched({
                'item': body.get('item'),
                'serial': body.get('serial'),
                'qty': body.get('qty'),
                'challan_number': body.get('challanNumber'),
                'transporter': body.get('transporter'),
                'lr_awb_number': body.get('lrAwbNumber'),
                'dispatch_date': body.get('dispatchDate'),
                'expected_delivery_date': body.get('expectedDeliveryDate'),
            })
        except UserError as e:
            _log(client.client_id, 'claims/dispatch', claim.chassis_number, f'invalid_state: {e}')
            return _json_response({'error': 'invalid_state', 'message': str(e)})

        _log(client.client_id, 'claims/dispatch', claim.chassis_number, claim.state)
        return _json_response({'claimNumber': claim.claim_number, 'status': claim.state})

    @http.route(
        '/elegomotors/warranty/claims/<string:claim_number>/acknowledge-receipt', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def acknowledge_receipt(self, claim_number, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response

        claim = request.env['elegomotors.warranty.claim'].sudo().search(
            [('claim_number', '=', claim_number)], limit=1
        )
        if not claim:
            _log(client.client_id, 'claims/acknowledge-receipt', '', 'claim_not_found')
            return _json_response({'error': 'claim_not_found'})

        try:
            claim.action_confirm_delivery()
        except UserError as e:
            _log(client.client_id, 'claims/acknowledge-receipt', claim.chassis_number, f'invalid_state: {e}')
            return _json_response({'error': 'invalid_state', 'message': str(e)})

        _log(client.client_id, 'claims/acknowledge-receipt', claim.chassis_number, claim.state)
        return _json_response({'claimNumber': claim.claim_number, 'status': claim.state})

    @http.route(
        '/elegomotors/warranty/claims/<string:claim_number>/failed-part-action', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def failed_part_action(self, claim_number, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        action = (body.get('action') or '').strip()
        if action not in ('return', 'scrap', 'retain'):
            return _json_response(
                {'error': 'missing_or_invalid_fields', 'fields': ['action']}, status=400
            )

        claim = request.env['elegomotors.warranty.claim'].sudo().search(
            [('claim_number', '=', claim_number)], limit=1
        )
        if not claim:
            _log(client.client_id, 'claims/failed-part-action', '', 'claim_not_found')
            return _json_response({'error': 'claim_not_found'})

        try:
            claim.action_record_failed_part_action(action, body.get('evidencePhotoBase64'))
        except UserError as e:
            _log(client.client_id, 'claims/failed-part-action', claim.chassis_number, f'invalid_state: {e}')
            return _json_response({'error': 'invalid_state', 'message': str(e)})

        _log(client.client_id, 'claims/failed-part-action', claim.chassis_number, claim.state)
        return _json_response({'claimNumber': claim.claim_number, 'status': claim.state})

    # --- Approve / Reject — Elego Connect HQ app, 2026-09-08 -------------
    # Previously deliberately manual-only (needs a real Warranty Manager
    # user — see _get_warranty_approver's comment for exactly why `sudo()`
    # alone was never enough). `actorLabel` is the real HQ user who
    # actually clicked Approve/Reject in the app — posted as a chatter
    # note so Odoo's own audit trail stays honest about who really
    # requested it, even though the state change itself is attributed to
    # the dedicated Elego Connect approver identity. Elego Connect's own
    # backend additionally writes its own AuditLog row for this (see
    # api/src/warranty/warranty.service.ts) — the real human-accountable
    # record now lives on both sides, not lost.
    @http.route(
        '/elegomotors/warranty/claims/<string:claim_number>/approve', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def approve_claim(self, claim_number, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        claim = request.env['elegomotors.warranty.claim'].sudo().search(
            [('claim_number', '=', claim_number)], limit=1
        )
        if not claim:
            _log(client.client_id, 'claims/approve', '', 'claim_not_found')
            return _json_response({'error': 'claim_not_found'})

        actor_label = (body.get('actorLabel') or '').strip()
        try:
            claim.with_context(elego_connect_trusted_api=True).action_approve()
            if actor_label:
                claim.message_post(
                    body=f'(Requested via Elego Connect by {actor_label})',
                    message_type='comment', subtype_xmlid='mail.mt_comment',
                )
        except UserError as e:
            _log(client.client_id, 'claims/approve', claim.chassis_number, f'invalid_state: {e}')
            return _json_response({'error': 'invalid_state', 'message': str(e)})

        _log(client.client_id, 'claims/approve', claim.chassis_number, claim.state)
        return _json_response({'claimNumber': claim.claim_number, 'status': claim.state})

    @http.route(
        '/elegomotors/warranty/claims/<string:claim_number>/reject', type='http',
        auth='public', methods=['POST'], csrf=False,
    )
    def reject_claim(self, claim_number, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        reason = (body.get('reason') or '').strip()
        if not reason:
            return _json_response(
                {'error': 'missing_or_invalid_fields', 'fields': ['reason']}, status=400
            )

        claim = request.env['elegomotors.warranty.claim'].sudo().search(
            [('claim_number', '=', claim_number)], limit=1
        )
        if not claim:
            _log(client.client_id, 'claims/reject', '', 'claim_not_found')
            return _json_response({'error': 'claim_not_found'})

        actor_label = (body.get('actorLabel') or '').strip()
        try:
            wizard = request.env['elegomotors.warranty.claim.reject.wizard'].sudo().with_context(
                elego_connect_trusted_api=True
            ).create({
                'claim_id': claim.id,
                'reason': reason,
            })
            wizard.with_context(elego_connect_trusted_api=True).action_confirm()
            if actor_label:
                claim.message_post(
                    body=f'(Requested via Elego Connect by {actor_label})',
                    message_type='comment', subtype_xmlid='mail.mt_comment',
                )
        except UserError as e:
            _log(client.client_id, 'claims/reject', claim.chassis_number, f'invalid_state: {e}')
            return _json_response({'error': 'invalid_state', 'message': str(e)})

        _log(client.client_id, 'claims/reject', claim.chassis_number, claim.state)
        return _json_response({'claimNumber': claim.claim_number, 'status': claim.state})

    # Read-only view of the warranty policy rules Odoo applies (duration, cycle
    # limit, water-damage cover, per component and context). Odoo stays the only
    # place a rule is created or changed — registration and claim eligibility
    # read them from here — so Elego Connect only displays them (Masters →
    # Warranty policy rules) instead of keeping a second copy that could drift.
    @http.route(
        '/elegomotors/warranty/policy-rules', type='http', auth='public',
        methods=['GET'], csrf=False,
    )
    def policy_rules(self, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response

        rules = request.env['elegomotors.warranty.policy.rule'].sudo().with_context(
            active_test=False
        ).search([], order='component, context, battery_type, id')
        _log(client.client_id, 'policy-rules', '', f'{len(rules)} rules')
        return _json_response({
            'rules': [{
                'id': rule.id,
                'component': rule.component,
                'context': rule.context,
                'batteryType': rule.battery_type or None,
                'durationMonths': rule.duration_months,
                'cycleLimit': rule.cycle_limit or 0,
                'waterDamageCovered': bool(rule.water_damage_covered),
                'active': bool(rule.active),
            } for rule in rules],
        })


class ConnectWarrantyClaimApi(WarrantyApiController):
    """Overrides two elegomotors_setup routes (same URLs) for Elego Connect.

    POST /elegomotors/warranty/claims — when the caller names the filing dealer
    (dealerCode), the claim is that dealer's (E2E-1205 AS-04, product decision 3:
    a dealer may file a claim on a bike another dealer sold). The selling dealer
    stays on the claim as selling_dealer_id. Also idempotent (G20): the same
    dealer filing again for the same registration while a claim is still open
    gets that claim back (duplicate: true) instead of a second one — so a
    retry after a lost response cannot double-file. Without dealerCode the
    original route runs unchanged.

    GET /elegomotors/warranty/claims/<n> — adds the dealer steps after dispatch
    (deliveryConfirmed, failedPartAction) and both dealers.
    """

    @http.route()
    def file_claim(self, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response
        body, error_response = _parse_json_body()
        if error_response:
            return error_response

        dealer_code = (body.get('dealerCode') or '').strip()
        if not dealer_code:
            return super().file_claim(**kwargs)

        chassis_number = (body.get('chassisNumber') or '').strip()
        component = (body.get('component') or '').strip()
        claim_type = (body.get('claimType') or '').strip()
        repair_location = (body.get('repairLocation') or '').strip()
        reason = (body.get('reason') or '').strip()
        missing = [
            name for name, val in [
                ('chassisNumber', chassis_number), ('component', component),
                ('claimType', claim_type), ('repairLocation', repair_location),
                ('reason', reason),
            ] if not val
        ]
        if missing:
            return _json_response({'error': 'missing_fields', 'fields': missing}, status=400)

        env = request.env
        dealer = env['res.partner'].sudo().search([('x_dealer_code', '=', dealer_code)], limit=1)
        if not dealer:
            _log(client.client_id, 'claims', chassis_number, 'invalid_dealer_code')
            return _json_response({'error': 'invalid_dealer_code'})

        registration = env['elegomotors.warranty.registration'].sudo().search([
            ('chassis_number', '=', chassis_number),
            ('component', '=', component),
            ('state', '=', 'active'),
        ], limit=1)
        if not registration:
            _log(client.client_id, 'claims', chassis_number, 'no_active_registration')
            return _json_response({'error': 'no_active_registration_for_component'})

        Claim = env['elegomotors.warranty.claim'].sudo()
        existing = Claim.search([
            ('registration_id', '=', registration.id),
            ('dealer_id', '=', dealer.id),
            ('state', 'not in', CLOSED_CLAIM_STATES),
        ], order='id desc', limit=1)
        if existing:
            _log(client.client_id, 'claims', chassis_number, f'duplicate of {existing.claim_number}')
            return _json_response({
                'claimNumber': existing.claim_number, 'status': existing.state, 'duplicate': True,
            })

        claim = Claim.create({
            'registration_id': registration.id,
            'filing_dealer_id': dealer.id,
            'faulty_part_name': body.get('faultyPartName') or component,
            'faulty_part_serial': body.get('faultyPartSerial'),
            'faulty_part_photo': body.get('photoBase64'),
            'reason': reason,
            'reported_usage': body.get('reportedUsage') or 0,
            'claim_type': claim_type,
            'repair_location': repair_location,
            'state': 'submitted',
        })
        if registration.dealer_id and registration.dealer_id != dealer:
            claim.message_post(
                body=f'Filed by {dealer.name}. The bike was sold by {registration.dealer_id.name}.',
            )
        _log(client.client_id, 'claims', chassis_number, claim.claim_number)
        return _json_response({'claimNumber': claim.claim_number, 'status': claim.state})

    @http.route()
    def claim_status(self, claim_number, **kwargs):
        client, error_response = _require_bearer_token()
        if error_response:
            return error_response

        claim = request.env['elegomotors.warranty.claim'].sudo().search(
            [('claim_number', '=', claim_number)], limit=1
        )
        _log(client.client_id, 'claims/status', claim.chassis_number if claim else '', claim_number)
        if not claim:
            return _json_response({'error': 'claim_not_found'})
        return _json_response({
            'claimNumber': claim.claim_number,
            'status': claim.state,
            'claimType': claim.claim_type,
            'faultyPartName': claim.faulty_part_name,
            'reason': claim.reason,
            'rejectionReason': claim.rejection_reason or None,
            'dealerCode': claim.dealer_id.x_dealer_code or None,
            'sellingDealerCode': claim.selling_dealer_id.x_dealer_code or None,
            'deliveryConfirmed': claim._delivery_confirmed(),
            'failedPartAction': claim.failed_part_action or None,
        })
