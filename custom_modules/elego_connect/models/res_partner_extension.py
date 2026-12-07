# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models


class ResPartnerConnectExtension(models.Model):
    _inherit = 'res.partner'

    x_dealer_territory = fields.Char(
        string='Dealer Territory (Elego Connect)',
        help='Set by Elego HQ when approving a dealer registration in Elego '
             'Connect — used for inquiry auto-assignment by pincode/territory. '
             'x_dealer_code (elegomotors_setup) is the join key between Odoo '
             'and Elego Connect; this field is Elego-Connect-specific, hence '
             'living in this module rather than elegomotors_setup.',
    )

    @api.model
    def _connect_india_state(self, state_code=None, gstin=None):
        """res.country.state for a GST state code ('27' = Maharashtra), the
        same two digits a GSTIN starts with. Falls back to the GSTIN when no
        code is given. Empty recordset when neither resolves."""
        State = self.env['res.country.state'].sudo()
        if 'l10n_in_tin' not in State._fields:
            return State.browse()
        india = self.env.ref('base.in', raise_if_not_found=False)
        for code in (state_code, (gstin or '')[:2]):
            code = str(code or '').strip()
            if not re.fullmatch(r'\d{2}', code):
                continue
            domain = [('l10n_in_tin', '=', code)]
            if india:
                domain.append(('country_id', '=', india.id))
            state = State.search(domain, limit=1)
            if state:
                return state
        return State.browse()

    @api.model
    def _connect_dealer_address_vals(self, body, gstin=None):
        """Address values for a dealer partner from the Elego Connect
        /connect/dealers payload (street, city, zip, stateCode): state from
        the GST state code or else the GSTIN, country India.

        Only what Connect actually sent is returned, so a retry or a later
        sync without an address never blanks an address someone typed in
        Odoo. The state drives the tax invoice's place of supply and the
        receiver's State / State Code (E2E FND-06 / D10)."""
        vals = {}
        for key in ('street', 'city', 'zip'):
            value = str(body.get(key) or '').strip()
            if value:
                vals[key] = value
        state = self._connect_india_state(body.get('stateCode'), gstin)
        if state:
            vals['state_id'] = state.id
            vals['country_id'] = state.country_id.id
        elif vals:
            india = self.env.ref('base.in', raise_if_not_found=False)
            if india:
                vals['country_id'] = india.id
        return vals
