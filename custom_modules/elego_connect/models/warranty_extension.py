# -*- coding: utf-8 -*-
"""Extends elegomotors_setup's elegomotors.warranty.claim with the fuller
status timeline and dispatch/failed-part-action data the Elego Connect app's
warranty screens need — see docs/09-module-warranty.md §9.2 in the app's own
design repo: "Odoo's current model only has 5 states (draft/submitted/
approved/rejected/completed); the requirement doc's status list has 11."

Deliberately done via _inherit here (Elego Connect module) rather than
editing elegomotors_setup/models/warranty.py directly — keeps that
already-shipped module's own file untouched; this module owns everything
Elego-Connect-specific, and depends on elegomotors_setup for the base model.

Odoo 18 requires `ondelete` behavior for every selection_add value — 'set
default' just means: if this module is ever uninstalled, any claim sitting
in one of these states falls back to the base module's default ('draft')
rather than leaving an invalid value in the column.
"""
from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.osv import expression

# A claim in one of these is finished; a new claim on the same part is a new claim.
CLOSED_CLAIM_STATES = (
    'completed', 'rejected', 'cancelled', 'closed', 'failed_part_returned_scrapped',
)


class WarrantyClaimConnectExtension(models.Model):
    _inherit = 'elegomotors.warranty.claim'

    state = fields.Selection(selection_add=[
        ('more_info_required', 'More Information Required'),
        ('under_inspection', 'Under Inspection'),
        ('partially_approved', 'Partially Approved'),
        ('replacement_ready', 'Replacement Ready'),
        ('dispatched', 'Dispatched'),
        ('delivered_confirmed', 'Delivered / Dealer Confirmed'),
        ('failed_part_returned_scrapped', 'Failed Part Returned / Scrapped'),
        ('closed', 'Closed'),
    ], ondelete={
        'more_info_required': 'set default',
        'under_inspection': 'set default',
        'partially_approved': 'set default',
        'replacement_ready': 'set default',
        'dispatched': 'set default',
        'delivered_confirmed': 'set default',
        'failed_part_returned_scrapped': 'set default',
        'closed': 'set default',
    })

    # --- Whose claim it is (E2E-1205 AS-04, product decision 3) ---------------
    # A dealer may file a claim on a bike another dealer sold (servicing at any
    # dealer). The claim belongs to the FILING dealer — Elego Connect lists it
    # under them, the replacement goes to them — so dealer_id (related to the
    # registration's selling dealer in elegomotors_setup) becomes "the filing
    # dealer, else the selling dealer". The selling dealer stays on the claim
    # as information. Claims filed before this (no filing_dealer_id) keep the
    # selling dealer, exactly as before.
    filing_dealer_id = fields.Many2one(
        'res.partner', string='Filed by Dealer', copy=False, index=True,
        help='The dealer who filed this claim through Elego Connect.',
    )
    selling_dealer_id = fields.Many2one(
        related='registration_id.dealer_id', store=True, string='Sold by Dealer',
    )
    dealer_id = fields.Many2one(
        'res.partner', related=False, compute='_compute_dealer_id', store=True,
        string='Dealer', index=True,
        help='The dealer whose claim this is: the dealer who filed it, or the '
             'selling dealer for a claim filed without one.',
    )

    @api.depends('filing_dealer_id', 'registration_id.dealer_id')
    def _compute_dealer_id(self):
        for rec in self:
            rec.dealer_id = rec.filing_dealer_id or rec.registration_id.dealer_id

    # --- Replacement dispatch — POST /elegomotors/warranty/claims/<n>/dispatch
    dispatch_item = fields.Char(string='Dispatched Item')
    dispatch_serial = fields.Char(string='Dispatched Serial/Lot')
    dispatch_qty = fields.Integer(string='Dispatched Qty', default=1)
    dispatch_challan_number = fields.Char(string='Delivery Challan No.')
    dispatch_transporter = fields.Char(string='Transporter')
    dispatch_lr_awb_number = fields.Char(string='LR / AWB Number')
    dispatch_date = fields.Date()
    dispatch_expected_delivery_date = fields.Date(string='Expected Delivery')

    # --- Failed-part disposition — POST .../failed-part-action
    failed_part_action = fields.Selection([
        ('return', 'Returned to Elego'),
        ('scrap', 'Scrapped with company approval'),
        ('retain', 'Retained pending instruction'),
    ], copy=False)
    failed_part_action_evidence = fields.Image(max_width=1920, max_height=1920)
    failed_part_action_date = fields.Date()
    # When the dealer confirmed the replacement arrived. Kept apart from the
    # state because the two dealer steps after dispatch — confirming receipt
    # and recording the failed part — may happen in either order (AS-03).
    delivery_confirmed_date = fields.Datetime(string='Replacement Received', copy=False)

    def action_mark_dispatched(self, vals):
        """vals: item, serial, qty, challan_number, transporter, lr_awb_number,
        dispatch_date, expected_delivery_date — see connect_warranty_api.py."""
        self.ensure_one()
        if self.state not in ('approved', 'partially_approved'):
            raise UserError('Only an approved claim can be marked as dispatched.')
        self.write({
            'dispatch_item': vals.get('item'),
            'dispatch_serial': vals.get('serial'),
            'dispatch_qty': vals.get('qty') or 1,
            'dispatch_challan_number': vals.get('challan_number'),
            'dispatch_transporter': vals.get('transporter'),
            'dispatch_lr_awb_number': vals.get('lr_awb_number'),
            'dispatch_date': vals.get('dispatch_date'),
            'dispatch_expected_delivery_date': vals.get('expected_delivery_date'),
            'state': 'dispatched',
        })
        self.message_post(
            body=f'Replacement dispatched via {vals.get("transporter") or "—"}, '
                 f'LR/AWB {vals.get("lr_awb_number") or "—"}.',
        )

    # States in which the dealer's two post-dispatch steps can be recorded.
    _AFTER_DISPATCH = ('dispatched', 'delivered_confirmed', 'failed_part_returned_scrapped')

    def _delivery_confirmed(self):
        self.ensure_one()
        return bool(self.delivery_confirmed_date) or self.state == 'delivered_confirmed'

    def _state_after_dealer_steps(self):
        """dispatched until the replacement is confirmed received; then
        delivered_confirmed until the failed part is dealt with; then
        failed_part_returned_scrapped. A part kept at the dealer ('retain',
        pending Elego's instruction) counts as dealt with, and can still be
        changed to return or scrap later."""
        self.ensure_one()
        if not self._delivery_confirmed():
            target = 'dispatched'
        else:
            target = 'failed_part_returned_scrapped' if self.failed_part_action else 'delivered_confirmed'
        # Never move backwards: a claim that reached failed_part_returned_scrapped
        # under the old rule (failed part recorded before receipt) stays there.
        if self._AFTER_DISPATCH.index(self.state) > self._AFTER_DISPATCH.index(target):
            return self.state
        return target

    def action_confirm_delivery(self):
        """POST /elegomotors/warranty/claims/<n>/acknowledge-receipt — the
        dealer confirms the replacement dispatched above physically arrived.
        Allowed before or after the failed-part step; confirming twice is a
        no-op (a retry must not fail)."""
        self.ensure_one()
        if self.state not in self._AFTER_DISPATCH:
            raise UserError('The replacement has not been dispatched yet.')
        if self._delivery_confirmed():
            return
        self.write({'delivery_confirmed_date': fields.Datetime.now()})
        self.write({'state': self._state_after_dealer_steps()})
        self.message_post(body='Dealer confirmed receipt of the dispatched replacement.')

    def action_record_failed_part_action(self, action, evidence_base64=None):
        """POST .../failed-part-action — what the dealer did with the failed
        part: return it to Elego, scrap it (with company approval) or keep it
        pending instruction. Allowed before or after confirming the
        replacement. Once returned or scrapped it is final; recording the same
        action again is a no-op (a retry must not fail)."""
        self.ensure_one()
        if action not in ('return', 'scrap', 'retain'):
            raise UserError('failed_part_action must be one of: return, scrap, retain.')
        if self.state not in self._AFTER_DISPATCH:
            raise UserError('The replacement has not been dispatched yet.')
        current = self.failed_part_action
        if current and current != 'retain':
            if current == action:
                if evidence_base64 and not self.failed_part_action_evidence:
                    self.write({'failed_part_action_evidence': evidence_base64})
                return
            raise UserError('What was done with the failed part is already recorded.')
        vals = {
            'failed_part_action': action,
            'failed_part_action_date': fields.Date.today(),
        }
        if evidence_base64:
            vals['failed_part_action_evidence'] = evidence_base64
        self.write(vals)
        self.write({'state': self._state_after_dealer_steps()})
        self.message_post(body=f'Dealer recorded failed-part action: {action}.')


class WarrantyRegistrationConnectExtension(models.Model):
    """Un-registration of a sold bike's warranty when the dealer's sale is
    returned or cancelled in Elego Connect (POST /elegomotors/warranty/unregister,
    connect_warranty_api.py) — the inverse of POST /elegomotors/warranty/register.

    Nothing is deleted: the registrations move to the new 'unregistered'
    state with who / when / why kept on them and in their chatter. The bike
    can then be registered again for its next sale (the register override in
    connect_warranty_api.py ignores unregistered rows when it checks
    already_registered). Unlike 'voided' (HQ cancelling a warranty that
    stays sold), 'unregistered' means the sale itself was undone.
    """
    _inherit = 'elegomotors.warranty.registration'

    state = fields.Selection(selection_add=[
        ('unregistered', 'Unregistered'),
    ], ondelete={
        # If this module is ever uninstalled, an unregistered warranty must not
        # come back to life as 'active' (the base default): it becomes voided.
        'unregistered': 'set voided',
    })
    warranty_status = fields.Selection(selection_add=[
        ('unregistered', 'Unregistered'),
    ])

    unregistered_at = fields.Datetime(string='Unregistered On', copy=False, readonly=True)
    unregistered_by = fields.Char(
        string='Unregistered By', copy=False, readonly=True,
        help='The person who returned / cancelled the sale in Elego Connect.',
    )
    unregister_reason = fields.Char(string='Unregister Reason', copy=False, readonly=True)
    unregister_client_id = fields.Char(
        string='Unregistered Via', copy=False, readonly=True,
        help='The API client that requested the un-registration.',
    )

    @api.depends('state', 'end_date')
    def _compute_warranty_status(self):
        super()._compute_warranty_status()
        for rec in self:
            if rec.state == 'unregistered':
                rec.warranty_status = 'unregistered'

    @api.model
    def _search_warranty_status(self, operator, value):
        domain = super()._search_warranty_status(operator, value)
        values = value if isinstance(value, (list, tuple)) else [value]
        negate = operator in ('!=', 'not in')
        if ('unregistered' in values) != negate:
            return expression.OR([domain, [('state', '=', 'unregistered')]])
        return domain

    def connect_unregister(self, reason, actor_label=None, client_id=None):
        """Mark these (active) registrations unregistered and note it on each.
        Returns the open claims on them (a warning for the caller — the claims
        themselves are left as they are)."""
        now = fields.Datetime.now()
        self.write({
            'state': 'unregistered',
            'unregistered_at': now,
            'unregistered_by': actor_label or False,
            'unregister_reason': reason,
            'unregister_client_id': client_id or False,
        })
        author = self.env.ref('base.user_root').sudo().partner_id
        by = f' by {actor_label}' if actor_label else ''
        for rec in self:
            rec.message_post(
                body=f'Warranty unregistered via Elego Connect{by}: {reason}',
                author_id=author.id,
                message_type='comment', subtype_xmlid='mail.mt_comment',
            )
        return self.claim_ids.filtered(lambda c: c.state not in CLOSED_CLAIM_STATES)
