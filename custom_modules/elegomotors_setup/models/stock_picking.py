# -*- coding: utf-8 -*-
import json
import logging
import math
from urllib.parse import quote

from markupsafe import Markup
from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare, format_amount

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    @api.model_create_multi
    def create(self, vals_list):
        # Show the Quotation Number as Source Document on customer deliveries,
        # not the Sales Order number: sale_stock sets origin = sale_order.name
        # directly in the creation vals (the order has already been renamed
        # to its SO number, EGO-SO-…, by then — see sale_order.py's
        # _assign_sale_order_number()). Matched here directly on the vals'
        # origin string, BEFORE creation: rewriting picking.sale_id after
        # super().create() doesn't reliably work, because sale_id is
        # computed from move_ids, and the procurement rule can create the
        # picking shell before its moves are attached — so sale_id isn't
        # guaranteed to resolve yet at that point. Matching on origin avoids
        # that timing dependency entirely, the same way the existing
        # fallback in _update_invoice_serials_on_delivery() below already
        # matches sale.order by name. Safe to override outright: nothing
        # else in this codebase matches sale.order by picking.origin except
        # that one fallback, which already prefers the real sale_id link first.
        for vals in vals_list:
            origin = vals.get('origin')
            if not origin:
                continue
            sale = self.env['sale.order'].search([('name', '=', origin)], limit=1)
            if sale and sale.x_quotation_number:
                vals['origin'] = sale.x_quotation_number
        return super().create(vals_list)

    # --- existing fields (d93d856) ---
    x_vendor_invoice_number = fields.Char(
        string='Vendor Invoice Number',
        copy=False,
        help='Supplier invoice reference captured during receipt.',
    )
    x_vendor_invoice_date = fields.Date(
        string='Vendor Invoice Date',
        copy=False,
        help='Date on the supplier invoice captured during receipt.',
    )

    # --- Gate Entry: pick an active PO for the selected vendor and auto-fill lines ---
    x_source_po_id = fields.Many2one(
        'purchase.order',
        string='Purchase Order',
        copy=False,
        domain="[('partner_id', '=', partner_id), ('x_receipt_complete', '=', False), ('state', 'in', ('purchase', 'done'))]",
        help='Select an open Purchase Order of the vendor above — the operation '
             'lines are filled automatically with the remaining (not yet received) '
             'quantities of that PO. Fully received or closed POs are not listed.',
    )

    @api.onchange('partner_id')
    def _onchange_partner_clear_source_po(self):
        # Vendor changed — a PO of the old vendor no longer applies
        if self.x_source_po_id and self.x_source_po_id.partner_id != self.partner_id:
            self.x_source_po_id = False

    @api.onchange('x_source_po_id')
    def _onchange_x_source_po_id(self):
        po = self.x_source_po_id
        if not po:
            return
        if not self.partner_id:
            self.partner_id = po.partner_id
        self.origin = po.name
        moves = [Command.clear()]
        for line in po.order_line:
            if line.display_type or line.product_id.type == 'service':
                continue
            kit_commands = self._ego_kit_component_commands(line)
            if kit_commands is not None:
                # CKD kit line: receive the individual parts, not the kit.
                moves.extend(kit_commands)
                continue
            qty_remaining = line.product_qty - line.qty_received
            if qty_remaining <= 0:
                continue
            # purchase_line_id links the move back to the PO so qty_received
            # updates on validation and picking.purchase_id resolves for the
            # auto vendor-bill logic in button_validate (Issue 4).
            moves.append(Command.create({
                'name': line.product_id.display_name,
                'product_id': line.product_id.id,
                'product_uom': line.product_uom.id,
                'product_uom_qty': qty_remaining,
                'x_qty_received': qty_remaining,
                'purchase_line_id': line.id,
                'location_id': self.location_id.id,
                'location_dest_id': self.location_dest_id.id,
                'picking_type_id': self.picking_type_id.id,
                'company_id': self.company_id.id,
            }))
        self.move_ids_without_package = moves

    def _ego_kit_component_commands(self, line):
        """GRN lines for a CKD kit PO line: one per kit PART, for what is still
        to receive of THAT part (ordered kits x parts per kit, less what earlier
        GRNs already received of it), so a part that arrived short is asked for
        again next time and one that arrived in full is not.

        Returns None when the line is not a CKD kit (the caller then handles it
        like any other line). Each part carries purchase_line_id, bom_line_id
        and cost_share so Odoo prices it from the kit price (purchase_mrp)."""
        self.ensure_one()
        bom = line._ckd_kit_bom()
        if not bom:
            return None
        kits = line.product_uom._compute_quantity(line.product_qty, bom.product_uom_id)
        _boms_done, lines_done = bom.sudo().explode(
            line.product_id, kits / (bom.product_qty or 1.0))
        received = {}
        for move in line.move_ids:
            if move.state == 'done' and move.bom_line_id and move.location_id.usage == 'supplier':
                received[move.bom_line_id.id] = received.get(move.bom_line_id.id, 0.0) + \
                    move.product_uom._compute_quantity(move.quantity, move.bom_line_id.product_uom_id)
        commands = []
        for bom_line, data in lines_done:
            remaining = data['qty'] - received.get(bom_line.id, 0.0)
            if float_compare(remaining, 0.0, precision_rounding=bom_line.product_uom_id.rounding) <= 0:
                continue
            commands.append(Command.create({
                'name': bom_line.product_id.display_name,
                'product_id': bom_line.product_id.id,
                'product_uom': bom_line.product_uom_id.id,
                'product_uom_qty': remaining,
                'x_qty_received': remaining,
                'purchase_line_id': line.id,
                'bom_line_id': bom_line.id,
                'cost_share': line._ckd_cost_share_for(bom_line, data.get('line_cost_share')) or 0.0,
                'location_id': self.location_id.id,
                'location_dest_id': self.location_dest_id.id,
                'picking_type_id': self.picking_type_id.id,
                'company_id': self.company_id.id,
            }))
        return commands

    def write(self, vals):
        res = super().write(vals)
        if vals.get('x_source_po_id'):
            # PO chosen (or carried onto a backorder) after the lines exist:
            # tie them to that PO's order lines so received quantities count.
            self.move_ids._ego_link_to_source_po()
        return res

    # --- CKD part merge: filter the Operations list itself, not with CSS ---
    #
    # A part shared by several CKD kits keeps one stock.move per kit (needed
    # for kit costing and each PO line's own Received), but the Operations
    # tab must show only ONE row for it (StockMove._compute_ckd_merge_display
    # picks the representative and marks every other sibling, plus any
    # cancelled CKD-kit component move, with x_ckd_merge_exclude). A view
    # domain cannot filter rows already loaded into an x2many, and decorating
    # a row with CSS only hides it on screen — Odoo's list pager still counts
    # it, so a receipt with many shared parts showed blank pages past the
    # point where a page was mostly hidden duplicates.
    #
    # move_ids_without_package itself is NOT a compute field (confirmed on
    # the live instance: its `compute` is None) — it is a plain One2many on
    # 'picking_id' with its own field-level domain (today:
    # ['|', ('package_level_id', '=', False), ('picking_type_entire_packs',
    # '=', False)]), which is what actually restricts which moves the
    # Operations tab (and its pager) ever load — unlike a view-level domain
    # attribute, a field's own Python domain genuinely filters the search
    # Odoo runs for the relation. So the right override is re-declaring the
    # field with that same domain ANDed with our own condition, not a
    # compute method of that name (an earlier version of this fix tried
    # that; it was silently never called, since nothing with that name
    # exists on the base field, and the duplicate rows stayed visible even
    # after the CSS hiding it was replacing was removed).
    #
    # move_ids keeps every real move untouched for validation, QC, kit
    # costing and backorders. A no-op for every transfer without a CKD kit,
    # and for the battery/charger lines of a CKD receipt (never flagged).
    move_ids_without_package = fields.One2many(
        'stock.move', 'picking_id', string="Stock moves not in package",
        domain=['&',
                '|', ('package_level_id', '=', False), ('picking_type_entire_packs', '=', False),
                ('x_ckd_merge_exclude', '=', False)],
    )

    # --- GRN header carry-forward onto the QC backorder ---
    # The PO, vendor invoice no./date (copy=False) and the Studio "Vehicle No"
    # captured on the GRN were left blank on the backorder Odoo creates for
    # the QC items, so Pratik had to re-enter them on the Inward QC screen
    # (and the PO picker is readonly there, so it could never be filled).

    def _ego_grn_header_field_names(self):
        names = ['x_source_po_id', 'x_vendor_invoice_number', 'x_vendor_invoice_date']
        # Vehicle No is a Studio field on production only — look it up by label
        # so this works on databases where it doesn't exist.
        names += [n for n, f in self._fields.items()
                  if n.startswith('x_') and f.string == 'Vehicle No']
        return names

    def _ego_grn_header_vals(self):
        """Non-empty GRN header values for this receipt, falling back up the
        backorder chain for any that are blank here."""
        self.ensure_one()
        vals = {}
        for name in self._ego_grn_header_field_names():
            src = self
            while src and not src[name]:
                src = src.backorder_id
            if src:
                vals[name] = self._fields[name].convert_to_write(src[name], src)
        return vals

    def _ego_fill_grn_header_from_source(self):
        """Fill only the blank GRN header fields from the backorder's source."""
        for picking in self.filtered(lambda p: p.backorder_id and p.picking_type_code == 'incoming'):
            vals = {
                k: v for k, v in picking.backorder_id._ego_grn_header_vals().items()
                if not picking[k]
            }
            if vals:
                picking.write(vals)

    def _create_backorder(self, *args, **kwargs):
        backorders = super()._create_backorder(*args, **kwargs)
        backorders._ego_fill_grn_header_from_source()
        return backorders

    @api.model
    def _backfill_grn_header_on_backorders(self):
        """Idempotent: fill blank GRN header fields on existing incoming
        backorders. Called from stock_picking_types_fix.xml on every upgrade."""
        self.search([
            ('backorder_id', '!=', False),
            ('picking_type_code', '=', 'incoming'),
            ('state', '!=', 'cancel'),
        ], order='id')._ego_fill_grn_header_from_source()

    # --- Issue 5/6: Gate Entry QC workflow state ---
    x_gate_entry_state = fields.Selection([
        ('pending_qc', 'Pending QC'),
        ('in_qc', 'In QC'),
        ('ready', 'Ready'),
    ], string='Gate Entry Status', default='pending_qc', copy=False,
       help='Custom QC workflow state for Gate Entry receipts only.')

    # --- Issue 12: replacement tracking ---
    x_pending_replacement_qty = fields.Float(
        string='Pending Replacement Qty',
        default=0.0,
        copy=False,
        help='Items awaiting replacement from vendor after QC failure.',
    )
    x_has_pending_replacement = fields.Boolean(
        string='Has Pending Replacement',
        compute='_compute_has_pending_replacement',
        store=True,
        help='True when replacement goods from vendor are still outstanding.',
    )
    x_qc_check_result_ids = fields.One2many(
        'elegomotors.qc.check.result', 'picking_id',
        string='QC Inspection Results',
        copy=False,
    )
    x_is_gate_entry = fields.Boolean(
        string='Is Gate Entry',
        compute='_compute_is_gate_entry',
        store=False,
    )
    x_qc_required_product_names = fields.Char(
        string='QC Products',
        compute='_compute_qc_display_fields',
        help='Products on this Gate Entry that require QC inspection.',
    )
    x_qc_serial_nos = fields.Char(
        string='QC Serial No(s)',
        compute='_compute_qc_display_fields',
        help='Serial/lot numbers already recorded against this Gate Entry\'s QC results.',
    )

    # OUT deliveries: True once Amit has assigned the bike serials via the
    # Scan Bike Serials wizard. Bike deliveries cannot be validated without
    # it — serials must come from scanning, never from auto-reservation.
    x_bike_serials_scanned = fields.Boolean(
        string='Bike Serials Scanned',
        default=False,
        copy=False,
    )

    # Outgoing Delivery Changes — audit trail of every reduce-qty /
    # replace-serial / change-bike action taken on this delivery.
    x_delivery_change_ids = fields.One2many(
        'elegomotors.delivery.change.log', 'picking_id',
        string='Delivery Changes', copy=False,
    )
    # Serial numbers picked on outgoing deliveries — traceability for SO → invoice flow
    x_picked_serial_nos = fields.Char(
        string='Serial No(s)',
        compute='_compute_picked_serial_nos',
        store=False,
        help='Serial/lot numbers of bike units picked in this outgoing delivery.',
    )

    # Battery/charger combined totals — a multi-bike delivery lists one
    # exploded "Battery Cell" / charger row per bike combo line (traceability
    # to each bike stays intact), which makes the real total hard to read at
    # a glance. This rolls them up into one summary table, mirroring the
    # "Hand Over With Bike(s): Battery: X  Charger: Y" line already shown
    # on the printed invoice (report_invoice.xml), but broken out per
    # battery/charger type with its cell count.
    x_battery_summary = fields.Html(
        string='Battery/Charger Totals',
        compute='_compute_battery_summary',
    )

    @api.depends('move_ids.product_id', 'move_ids.product_uom_qty',
                 'move_ids.state', 'move_ids.x_kit_pack_name',
                 'move_ids.x_battery_cell_hint')
    def _compute_battery_summary(self):
        for picking in self:
            if picking.picking_type_code != 'outgoing':
                picking.x_battery_summary = False
                continue
            totals = {}
            order = []
            for move in picking.move_ids.filtered(lambda m: m.state != 'cancel'):
                name_lower = (move.product_id.name or '').lower()
                if move.x_kit_pack_name:
                    # Any component exploded from a battery pack's phantom
                    # BOM belongs here under its pack's name, regardless of
                    # what the exploded component itself is named — a
                    # manually-created pack (e.g. the client's own 60V42Ah
                    # kit, adopted as-is in _ensure_battery_lead_60v42ah_adopted
                    # without renaming any of its component products) has no
                    # guarantee its cell product literally contains "battery
                    # cell" the way this module's own cells do, and was
                    # silently dropped from this table when that was the
                    # only way in.
                    key = move.x_kit_pack_name
                elif 'battery cell' in name_lower:
                    key = move.product_id.name
                elif 'charger' in name_lower or 'battery pack' in name_lower:
                    key = move.product_id.name
                else:
                    continue
                if key not in totals:
                    totals[key] = {'qty': 0.0, 'cells': move.x_battery_cell_hint or ''}
                    order.append(key)
                totals[key]['qty'] += move.product_uom_qty
            if not totals:
                picking.x_battery_summary = False
                continue
            rows = ''.join(
                '<tr><td>%s</td><td>%s</td><td style="text-align:right;">%s</td></tr>'
                % (key, totals[key]['cells'], '%g' % totals[key]['qty'])
                for key in order
            )
            picking.x_battery_summary = Markup(
                '<table class="table table-sm table-bordered" style="max-width:500px;">'
                '<thead><tr><th>Item</th><th>Cells</th><th>Total Qty</th></tr></thead>'
                '<tbody>%s</tbody></table>' % rows
            )

    # Consolidated Daily PI fields
    x_consolidated_mo_ids = fields.Many2many(
        'mrp.production',
        'stock_picking_consolidated_mo_rel',
        'picking_id',
        'production_id',
        string='Source Manufacturing Orders',
        copy=False,
        help='MOs whose components are aggregated into this consolidated daily PI.',
    )
    x_pi_model_key = fields.Char(
        string='PI Model Key',
        copy=False,
        index=True,
        help='Product template external ID key used for grouping and idempotency.',
    )

    @api.depends('picking_type_id')
    def _compute_is_gate_entry(self):
        gate_ref = self.env.ref(
            'elegomotors_setup.picking_type_gate_entry', raise_if_not_found=False
        )
        for picking in self:
            picking.x_is_gate_entry = bool(gate_ref and picking.picking_type_id == gate_ref)

    @api.depends('move_ids.product_id.x_qc_required', 'x_qc_check_result_ids.lot_id')
    def _compute_qc_display_fields(self):
        for picking in self:
            qc_moves = picking.move_ids.filtered(lambda m: m.product_id.x_qc_required)
            picking.x_qc_required_product_names = ', '.join(
                qc_moves.mapped('product_id.name')
            )
            lots = picking.x_qc_check_result_ids.mapped('lot_id').filtered(bool)
            picking.x_qc_serial_nos = ', '.join(lots.mapped('name'))

    @api.depends('move_line_ids', 'move_line_ids.lot_id', 'state',
                 'picking_type_code', 'x_bike_serials_scanned')
    def _compute_picked_serial_nos(self):
        for picking in self:
            if picking.picking_type_code == 'outgoing':
                # Only show serials that were actually scanned by the Store
                # (or on already-validated legacy transfers) — never Odoo's
                # auto-reserved lots, which do not represent the physical
                # bikes picked.
                if not picking.x_bike_serials_scanned and picking.state != 'done':
                    picking.x_picked_serial_nos = ''
                    continue
                lots = picking.move_line_ids.filtered(
                    lambda ml: ml.lot_id and ml.qty_done > 0
                ).mapped('lot_id.name')
                # Also include reserved (not yet done) lots so it's visible before validate
                if not lots:
                    lots = picking.move_line_ids.filtered(
                        lambda ml: ml.lot_id
                    ).mapped('lot_id.name')
                picking.x_picked_serial_nos = ', '.join(lots) if lots else ''
            else:
                picking.x_picked_serial_nos = ''

    @api.depends('x_pending_replacement_qty')
    def _compute_has_pending_replacement(self):
        for picking in self:
            picking.x_has_pending_replacement = picking.x_pending_replacement_qty > 0

    # Hide Validate from Pratik (group_qc_pass_operator) on incoming receipts.
    # Overrides Odoo's show_validate computed field, which every Validate button
    # in the form (stock, purchase_stock, etc.) reads for its visibility.
    @api.depends_context('uid')
    def _compute_show_validate(self):
        super()._compute_show_validate()
        is_inbound_op = self.env.user.has_group(
            'elegomotors_setup.group_inbound_operator'
        )
        for picking in self:
            if picking.picking_type_code == 'incoming' and not is_inbound_op:
                picking.show_validate = False

    # --- QC parameter checklist helpers ---

    def _create_qc_check_results(self):
        """Auto-create elegomotors.qc.check.result rows for every QC-required
        product move in this picking. Creates one row per parameter per
        SAMPLED unit (unit_index 1..sample_count) — sample_count is derived
        from the product's x_qc_sample_percent (Manohar/Admin-only setting,
        default 100%), so a bulk receipt doesn't force Pratik to fill a
        checklist for every single unit. At least 1 unit is always sampled
        unless the percentage is explicitly set to 0. Idempotent — skips
        (parameter, unit) pairs that already have a result record (safe to
        call multiple times)."""
        CheckResult = self.env['elegomotors.qc.check.result'].sudo()
        for picking in self:
            for move in picking.move_ids.filtered(lambda m: m.product_id.x_qc_required):
                tmpl = move.product_id.product_tmpl_id
                params = tmpl.x_qc_parameter_ids
                unit_count = max(1, int(move.x_qty_received or move.product_uom_qty))
                sample_pct = min(100.0, max(0.0, tmpl.x_qc_sample_percent))
                if sample_pct <= 0:
                    sample_count = 0
                else:
                    sample_count = min(unit_count, max(1, math.ceil(unit_count * sample_pct / 100.0)))
                existing = picking.x_qc_check_result_ids.filtered(
                    lambda r: r.move_id == move
                )
                existing_pairs = {(r.parameter_id.id, r.unit_index) for r in existing}
                for unit_idx in range(1, sample_count + 1):
                    for param in params:
                        if (param.id, unit_idx) not in existing_pairs:
                            CheckResult.create({
                                'picking_id': picking.id,
                                'move_id': move.id,
                                'parameter_id': param.id,
                                'unit_index': unit_idx,
                            })

    def _auto_route_qc_items(self):
        """Auto-route a mixed incoming receipt without a wizard popup.
        Non-QC items go to Store (qty_done = received), QC items get a
        backorder that is immediately placed in 'in_qc' state.
        Mirrors the logic in stock.picking.qc.wizard.action_send_qc_and_validate_others().
        """
        self.ensure_one()
        store_loc = self.env.ref('elegomotors_setup.location_ego_store')
        qc_inward_loc = self.env.ref(
            'elegomotors_setup.location_ego_qc_inward', raise_if_not_found=False
        )
        MoveL = self.env['stock.move.line']
        qc_names = ', '.join(
            self.move_ids.filtered(lambda m: m.product_id.x_qc_required).mapped('product_id.name')
        )
        non_qc_names = ', '.join(
            self.move_ids.filtered(lambda m: not m.product_id.x_qc_required).mapped('product_id.name')
        )
        # A receipt created by hand is still a draft here: confirm it before the
        # lines are rebuilt, or Odoo's confirm step at validation would top the
        # lines back up to the full ordered quantity (see _set_move_done_qty).
        if self.state == 'draft':
            self.action_confirm()
        # Create explicit move lines: non-QC fully done → Store, QC done=0 → QC Inward (backorder)
        for move in self.move_ids:
            move.move_line_ids.unlink()
            # Received is pre-filled with the demand, so 0 means "entered as
            # zero": that line is not posted (see action_gate_entry_approve_qc).
            qty = move.x_qty_received
            if not move.product_id.x_qc_required:
                move.x_qty_qc_passed = qty
                move.location_dest_id = store_loc.id
                MoveL.create({
                    'move_id': move.id,
                    'picking_id': self.id,
                    'product_id': move.product_id.id,
                    'product_uom_id': move.product_uom.id,
                    'qty_done': qty,
                    'location_id': move.location_id.id,
                    'location_dest_id': store_loc.id,
                })
            else:
                dest_id = qc_inward_loc.id if qc_inward_loc else move.location_dest_id.id
                move.location_dest_id = dest_id
                MoveL.create({
                    'move_id': move.id,
                    'picking_id': self.id,
                    'product_id': move.product_id.id,
                    'product_uom_id': move.product_uom.id,
                    'qty_done': 0,
                    'location_id': move.location_id.id,
                    'location_dest_id': dest_id,
                })
        result = self.with_context(skip_qc_wizard=True).button_validate()
        if isinstance(result, dict) and result.get('res_model') == 'stock.backorder.confirmation':
            backorder_wiz = self.env['stock.backorder.confirmation'].with_context(
                button_validate_picking_ids=self.ids,
                skip_qc_wizard=True,
            ).create({'pick_ids': [(4, self.id)]})
            backorder_wiz.process()
        backorder = self.backorder_ids[:1]
        if backorder:
            backorder._ego_drop_short_non_qc_lines()
            backorder.x_gate_entry_state = 'in_qc'
            backorder._create_qc_check_results()
            pratik = self.env.ref('elegomotors_setup.user_ego_pratik', raise_if_not_found=False)
            partner_ids = [pratik.partner_id.id] if pratik and pratik.partner_id else []
            backorder.message_post(
                body=Markup(
                    f"Auto-routed to QC by <b>{self.env.user.name}</b>. "
                    f"Items requiring inspection: <b>{qc_names}</b>.<br/>"
                    f"<b>Pratik:</b> Please inspect each item, enter QC Passed qty, "
                    f"then click <b>Approve QC</b>."
                ),
                partner_ids=partner_ids,
                message_type='comment',
                subtype_xmlid='mail.mt_comment',
            )
        return False

    def _ego_drop_short_non_qc_lines(self):
        """Keep only the QC items in the QC backorder.

        Splitting a receipt for QC holds the QC items back in a backorder, but
        Odoo also moves into it whatever the non-QC lines were short of the
        ordered quantity (ordered 1000, received 500 -> 500 on the backorder).
        That shortfall has nothing to do with QC and is not a GRN anyone asked
        for: it is simply still to arrive. Left there, QC would later "receive"
        it together with the QC items. Cancel those lines; the PO line keeps
        the remainder as "To Receive" and the user makes a new GRN when it
        comes.
        """
        for backorder in self:
            short = backorder.move_ids.filtered(
                lambda m: not m.product_id.x_qc_required and m.state not in ('done', 'cancel')
            )
            if not short:
                continue
            names = ', '.join(short.mapped('product_id.name'))
            short.sudo()._action_cancel()
            backorder.message_post(
                body=Markup(
                    f"Not carried over: <b>{names}</b> was received short of the ordered "
                    f"quantity. The rest is still to receive on the PO — make a new GRN "
                    f"when it arrives."
                ),
                message_type='comment',
                subtype_xmlid='mail.mt_comment',
            )

    @api.model
    def _set_move_done_qty(self, move, qty):
        """Make the move's lines add up to exactly `qty` — never `qty` per line.

        A QC backorder can carry more than one line per move (the qty-0
        placeholder created by _auto_route_qc_items travels to the backorder,
        and Odoo's auto-reservation of the supplier receipt can add another).
        Writing the full quantity on every line double-counts the receipt:
        Quantity shows 2x demand and the done move lines post 2x into stock.
        """
        picking = move.picking_id
        if picking and picking.state == 'draft':
            # A receipt that was created by hand stays in Draft until its final
            # validation, and a draft has no move lines yet. Writing the quantity
            # now only creates a line of `qty`; confirming the receipt later makes
            # Odoo auto-reserve the supplier receipt up to the FULL ordered
            # quantity, which tops the line back up and overwrites what was typed
            # (200 received became 500 posted). Confirm first so Odoo reserves the
            # ordered quantity now, then trim it down to `qty` below.
            picking.action_confirm()
        lines = move.move_line_ids
        if not lines:
            move.write({'quantity': qty})
        elif not lines.filtered('lot_id'):
            # Plain (untracked / no lot entered) lines are interchangeable:
            # keep one, drop the duplicates.
            (lines - lines[:1]).unlink()
            lines[:1].qty_done = qty
        else:
            # Lot-carrying lines can't be merged — spread qty across them.
            remaining = qty
            for ml in lines:
                take = min(remaining, ml.qty_done)
                ml.qty_done = take
                remaining -= take

    def _ego_close_completed_po_leftovers(self):
        """Cancel the untouched receipts still waiting for a PO line that this
        receipt has just completed.

        A partial receipt leaves a backorder for the shortfall (500 of 1000),
        and a second GRN made for the next delivery asks for the same 500, so
        when the line is complete the other one is a stale duplicate: left
        open it keeps the PO in the receipts to-do list, and validating it
        would receive the line twice. Only receipts nobody has worked on are
        closed: still pending QC, nothing picked and Received still equal to
        the demand. Anything with a typed quantity or started QC is left for a
        person to decide.

        Best effort: the validation that called this has already worked, so a
        failure here is logged and must never undo it.
        """
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                lines = self.move_ids.filtered(lambda m: m.state == 'done').mapped('purchase_line_id')
                for line in lines:
                    if float_compare(
                        line.qty_received, line.product_qty,
                        precision_rounding=line.product_uom.rounding,
                    ) < 0:
                        continue
                    leftovers = line.move_ids.filtered(
                        lambda m: m.picking_id and m.picking_id != self
                        and m.picking_id.picking_type_code == 'incoming'
                        and m.picking_id.x_gate_entry_state == 'pending_qc'
                        and m.location_id.usage == 'supplier'
                        and m.state not in ('done', 'cancel')
                        and not m.picked
                        and float_compare(
                            m.x_qty_received, m.product_uom_qty,
                            precision_rounding=m.product_uom.rounding,
                        ) == 0
                    )
                    for picking in leftovers.picking_id:
                        leftovers.filtered(lambda m: m.picking_id == picking).sudo()._action_cancel()
                        picking.message_post(
                            body=Markup(
                                f"Cancelled automatically: <b>{line.product_id.display_name}</b> "
                                f"on <b>{line.order_id.name}</b> was fully received on "
                                f"<b>{self.name}</b>, so this receipt would have received it again."
                            ),
                            message_type='comment',
                            subtype_xmlid='mail.mt_comment',
                        )
        except Exception:
            _logger.exception(
                'Closing the leftover receipts of a PO line completed by %s failed', self.name,
            )

    def action_gate_entry_approve_qc(self):
        """Pratik approves QC: sets qty_done per serial based on pass/fail results,
        blacklists failed serials immediately, routes the approved goods on to
        Store, then marks the picking ready."""
        self.ensure_one()
        MoveL = self.env['stock.move.line']
        store_loc = self.env.ref('elegomotors_setup.location_ego_store', raise_if_not_found=False)

        for move in self.move_ids:
            # QC-required moves arrive at EGO/QC Inward (Gate Entry -> in_qc routing).
            # Once approved they must land in EGO/Store — "Issue to Production"
            # sources components from Store only, so leaving them at QC Inward
            # would make them invisible to MO material reservation even though
            # the product's aggregate on-hand quantity looks correct.
            if store_loc:
                move.location_dest_id = store_loc.id
                move.move_line_ids.location_dest_id = store_loc.id

            qc_results = self.x_qc_check_result_ids.filtered(lambda r: r.move_id == move)
            lots_in_results = qc_results.mapped('lot_id').filtered(bool)

            if move.product_id.tracking in ('serial', 'lot') and lots_in_results:
                # Build per-lot pass/fail: a lot fails if ANY parameter row is 'fail'
                lot_pass = {}
                for r in qc_results:
                    if not r.lot_id:
                        continue
                    lid = r.lot_id.id
                    if lid not in lot_pass:
                        lot_pass[lid] = True
                    if r.result == 'fail':
                        lot_pass[lid] = False

                # Sampling safety net: a lot already reserved on this move
                # but with NO check-result rows (skipped by QC Sample %)
                # was never inspected — treat it as passed rather than
                # silently dropping it when move lines are rebuilt below.
                for ml in move.move_line_ids:
                    if ml.lot_id and ml.lot_id.id not in lot_pass:
                        lot_pass[ml.lot_id.id] = True

                # Rebuild move lines: 1 line per lot, qty_done=1 if pass, 0 if fail
                move.move_line_ids.unlink()
                passed_qty = 0
                for lot_id_val, passed in lot_pass.items():
                    lot = self.env['stock.lot'].browse(lot_id_val)
                    if passed:
                        passed_qty += 1
                        MoveL.create({
                            'move_id': move.id,
                            'picking_id': self.id,
                            'product_id': move.product_id.id,
                            'product_uom_id': move.product_uom.id,
                            'qty_done': 1.0,
                            'lot_id': lot.id,
                            'location_id': move.location_id.id,
                            'location_dest_id': move.location_dest_id.id,
                        })
                    else:
                        lot.sudo().x_blacklisted = True

                move.x_qty_qc_passed = passed_qty
            else:
                # Non-serial/lot tracked, or no lots entered: use aggregate x_qty_qc_passed.
                # Default to the full received quantity (all passed) unless Pratik
                # has explicitly entered a lower "QC Passed" value on this row while
                # inspecting — that lower value is what makes the remainder count
                # as QC Failed once approved. A line whose Received was set to 0
                # (nothing of it arrived) stays at 0 and goes to the backorder;
                # it must not fall back to the full ordered quantity. Received is
                # pre-filled with the demand when a move is created, so 0 only
                # ever means "entered as zero".
                qty = move.x_qty_qc_passed or move.x_qty_received
                move.x_qty_qc_passed = qty
                self._set_move_done_qty(move, qty)

        self.x_gate_entry_state = 'ready'
        amit = self.env.ref('elegomotors_setup.user_ego_amit', raise_if_not_found=False)
        partner_ids = [amit.partner_id.id] if amit and amit.partner_id else []
        self.message_post(
            body=Markup(
                f"QC approved by <b>{self.env.user.name}</b>. "
                f"Transfer is ready for Store validation (Amit)."
            ),
            partner_ids=partner_ids,
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

    # --- Req 10: auto-create QC results when ANY incoming picking is confirmed ---

    def action_confirm(self):
        result = super().action_confirm()
        for picking in self:
            if picking.picking_type_code == 'incoming':
                qc_moves = picking.move_ids.filtered(lambda m: m.product_id.x_qc_required)
                if qc_moves:
                    picking._create_qc_check_results()
        return result

    # --- Issue 12: clear replacement flag when replacements arrive ---

    def action_clear_pending_replacement(self):
        """Amit confirms replacement goods have been received — clears the flag."""
        self.ensure_one()
        self.x_pending_replacement_qty = 0.0
        self.message_post(
            body=f"Replacement goods confirmed received by {self.env.user.name}.",
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

    # --- MODIFIED: button_validate integrates Issues 5/6, 4, 9, 12 ---

    def button_validate(self):
        gate_entry_ref = self.env.ref(
            'elegomotors_setup.picking_type_gate_entry', raise_if_not_found=False
        )
        issue_type_ref = self.env.ref(
            'elegomotors_setup.picking_type_production_issue', raise_if_not_found=False
        )

        if not self.env.su:
            # --- Existing guard: picking-type group restriction ---
            for picking in self:
                group = picking.picking_type_id.group_id
                if group and self.env.user not in group.users:
                    raise AccessError(
                        f'You are not authorised to validate '
                        f'"{picking.picking_type_id.name}" transfers. '
                        f'Contact Manohar (Admin) if you need access.'
                    )

            # --- SO approval gate: outgoing deliveries of a confirmed but not
            #     yet approved Sales Order cannot be validated (shipped) ---
            for picking in self:
                if picking.picking_type_code == 'outgoing':
                    sale = getattr(picking, 'sale_id', False)
                    if sale and sale.pending_approval:
                        raise UserError(
                            f'{picking.name}: Sales Order {sale.name} is still '
                            f'awaiting approval from Rajshri (Accounts) or '
                            f'Manohar (MD). The delivery cannot be validated '
                            f'until the SO is approved.'
                        )

            # --- Blacklist gate: a QC-failed bike serial can never ship ---
            for picking in self:
                if picking.picking_type_code == 'outgoing':
                    bad = picking.move_line_ids.filtered(
                        lambda ml: ml.lot_id and ml.lot_id.x_blacklisted
                    )
                    if bad:
                        names = ', '.join(bad.mapped('lot_id.name'))
                        raise UserError(
                            f'{picking.name}: serial(s) {names} are blacklisted '
                            f'(QC failed) and cannot be shipped. Use "Scan Bike '
                            f'Serials" to pick different unit(s).'
                        )

            # --- PDI gate: a bike whose Pre-Delivery Inspection is not yet
            #     approved (pending or failed) can never ship. Mirrors the
            #     blacklist gate above.
            #     DISABLED for now (2026-08-16): the PDI workflow isn't fully
            #     rolled out yet, so it must not block deliveries — including
            #     from the mobile Barcode app's "Scan Bike Serials" flow.
            #     Flip PDI_GATE_ENABLED to True once PDI QC is in regular use. ---
            PDI_GATE_ENABLED = False
            if PDI_GATE_ENABLED:
                pdi_bike_tmpls = self.env['mrp.production']._get_ego_templates()
                for picking in self:
                    if picking.picking_type_code == 'outgoing':
                        unapproved = picking.move_line_ids.filtered(
                            lambda ml: ml.lot_id and ml.lot_id.x_pdi_state != 'passed'
                            and ml.lot_id.product_id.product_tmpl_id in pdi_bike_tmpls
                        )
                        if unapproved:
                            names = ', '.join(unapproved.mapped('lot_id.name'))
                            raise UserError(
                                f'{picking.name}: serial(s) {names} have not passed PDI '
                                f'(Pre-Delivery Inspection) yet. Complete PDI QC for these '
                                f'units before validating the delivery.'
                            )

            # --- Scan gate: bike serials must be assigned by scanning, never
            #     by Odoo's automatic reservation. Amit (Store) must run the
            #     Scan Bike Serials wizard before the delivery can validate.
            #
            #     Only blocks when NOTHING has been scanned at all — a
            #     delivery with at least one real scan is allowed through to
            #     super().button_validate() below, which is Odoo's own core
            #     button_validate() and already shows/creates the native
            #     "Create Backorder?" confirmation whenever a move's done
            #     quantity is short of its demand. This lets someone scan
            #     only part of what's demanded (deliberately keeping the
            #     rest for a backorder) and validate directly — no need to
            #     go through "Modify Delivery" first — while still refusing
            #     a delivery where not a single unit was ever scanned. ---
            bike_tmpls = self.env['mrp.production']._get_ego_templates()
            for picking in self:
                if picking.picking_type_code != 'outgoing' or picking.x_bike_serials_scanned or not bike_tmpls:
                    continue
                bike_moves = picking.move_ids.filtered(
                    lambda m: m.product_id.product_tmpl_id in bike_tmpls and m.state not in ('done', 'cancel')
                )
                if not bike_moves:
                    continue
                any_scanned = any(
                    m.move_line_ids.filtered(lambda ml: ml.qty_done > 0) for m in bike_moves
                )
                if not any_scanned:
                    raise UserError(
                        f'{picking.name}: bike serial numbers must be assigned '
                        f'by scanning the physical units. Click "Scan Bike '
                        f'Serials" and scan each bike before validating.'
                    )

            # --- Issue 5/6 + QC-required products: smart QC routing ---
            for picking in self:
                if picking.picking_type_code != 'incoming':
                    continue  # not an incoming receipt — skip

                # The wizard sets this flag when it calls button_validate itself
                if self.env.context.get('skip_qc_wizard'):
                    continue

                if picking.x_gate_entry_state == 'in_qc':
                    # QC started but Pratik hasn't approved yet
                    raise UserError(
                        f'{picking.name}: QC inspection is in progress. '
                        f'Wait for Pratik (Quality) to click Approve QC.'
                    )

                if picking.x_gate_entry_state == 'pending_qc':
                    qc_moves = picking.move_ids.filtered(
                        lambda m: m.product_id.x_qc_required
                    )
                    non_qc_moves = picking.move_ids.filtered(
                        lambda m: not m.product_id.x_qc_required
                    )
                    if qc_moves and non_qc_moves:
                        # Mixed: auto-route QC to backorder → in_qc, non-QC to Store
                        return picking._auto_route_qc_items()
                    elif qc_moves and not non_qc_moves:
                        # All QC-required → route to QC Inward, block validation
                        qc_inward_loc = self.env.ref(
                            'elegomotors_setup.location_ego_qc_inward', raise_if_not_found=False
                        )
                        if qc_inward_loc:
                            for move in qc_moves:
                                move.location_dest_id = qc_inward_loc.id
                                for ml in move.move_line_ids:
                                    ml.location_dest_id = qc_inward_loc.id
                        picking.x_gate_entry_state = 'in_qc'
                        picking._create_qc_check_results()
                        pratik = self.env.ref(
                            'elegomotors_setup.user_ego_pratik', raise_if_not_found=False
                        )
                        partner_ids = [pratik.partner_id.id] if pratik and pratik.partner_id else []
                        picking.message_post(
                            body=Markup(
                                f"Material auto-sent to QC by <b>{self.env.user.name}</b>. "
                                f"<b>Pratik:</b> Please perform inward QC inspection, "
                                f"enter QC Passed quantity, then click <b>Approve QC</b>."
                            ),
                            partner_ids=partner_ids,
                            message_type='comment',
                            subtype_xmlid='mail.mt_comment',
                        )
                        return False
                    else:
                        # All non-QC → bypass gate, validate directly to Store
                        store_loc = self.env.ref('elegomotors_setup.location_ego_store')
                        for move in picking.move_ids:
                            move.location_dest_id = store_loc.id
                            qty = move.x_qty_received
                            move.x_qty_qc_passed = qty
                            move.move_line_ids.location_dest_id = store_loc.id
                            picking._set_move_done_qty(move, qty)
                        picking.x_gate_entry_state = 'ready'

                elif picking.x_gate_entry_state != 'ready':
                    state_label = dict(
                        picking._fields['x_gate_entry_state'].selection
                    ).get(picking.x_gate_entry_state, picking.x_gate_entry_state)
                    raise UserError(
                        f'{picking.name}: Cannot validate. '
                        f'Current QC status: {state_label}'
                    )

        # --- Non-bike delivery lines default to sourcing from EGO/Finished
        #     Goods (the outgoing picking type's own default location) —
        #     correct for bikes, which are properly staged there after QC
        #     pass, but wrong for standalone battery/charger/accessory items:
        #     they live in EGO/Store and are never moved to FG. Left
        #     uncorrected, a validated delivery for e.g. a battery-only order
        #     (or the battery/charger lines of a bike combo) silently
        #     decrements — goes negative on — Finished Goods instead of the
        #     Store stock that's actually there, and the real on-hand
        #     quantity never moves. Runs for every outgoing delivery, not
        #     just bike-serial-scanned ones, since a pure accessory order has
        #     nothing to scan at all.
        store_loc = self.env.ref('elegomotors_setup.location_ego_store', raise_if_not_found=False)
        fg_loc = self.env.ref('elegomotors_setup.location_ego_fg', raise_if_not_found=False)
        bike_tmpls_for_location = self.env['mrp.production']._get_ego_templates()
        if store_loc and fg_loc:
            for picking in self:
                if picking.picking_type_code != 'outgoing':
                    continue
                for move in picking.move_ids.filtered(
                    lambda m: m.state not in ('done', 'cancel')
                    and m.product_id.product_tmpl_id not in bike_tmpls_for_location
                    and m.location_id == fg_loc
                ):
                    move.location_id = store_loc.id
                    move.move_line_ids.write({'location_id': store_loc.id})

        # --- Kit/accessory completion: once a bike unit's own serial has
        #     been scanned, its battery-pack kit components exploded onto
        #     the same delivery (Battery Cell, Charger — plain
        #     quantity-tracked, no lot) are otherwise left however Odoo's
        #     own reservation left them. The Scan Bike Serials wizard only
        #     ever touches the bike's own move line, so these sibling moves
        #     can validate at qty_done=0 even though the physical units
        #     ship with the bike, and on-hand stock for them never actually
        #     decreases. Force them to their full demand here.
        #
        #     Scoped per bike move via the same _combo_accessory_moves()
        #     link Change Bike/Modify Delivery already use to tie a
        #     battery/charger to its own bike line — NOT gated on
        #     x_bike_serials_scanned (whether every bike on the whole
        #     delivery is scanned). A prior version used that whole-delivery
        #     gate, so a single model/colour out of stock (and so never
        #     scanned) silently blocked this completion for every OTHER
        #     bike on the same delivery too — their own batteries/chargers
        #     validated at qty_done=0 and followed the unavailable bike's
        #     into the backorder even though the bike itself had shipped
        #     (confirmed live on EGO/OUT/00469 -> EGO/OUT/00470). Per-move
        #     scoping means a partial shipment ships each scanned bike's own
        #     battery/charger with it; only the unscanned bikes' components
        #     correctly fall through to the backorder. On a line of several
        #     bikes with only some scanned, the accessories ship in the same
        #     proportion (_ego_complete_combo_accessories). Serial/lot-tracked
        #     components are left alone — none exist among today's
        #     battery/charger kit parts, and forcing a lot choice isn't safe
        #     to guess.
        self._ego_complete_combo_accessories()

        # A QC-approved receipt posts exactly what QC passed. Approve QC trims
        # the lines to that quantity, but the move then waits partially
        # available for this validation, and Odoo's reservation tops such a
        # supplier receipt back up to the full ordered quantity (the nightly
        # scheduler does it to every one; StockMove._action_assign now skips
        # them). Put the approved quantity back here so a top-up can never be
        # what gets posted. Matches only the top-up itself (lines back at the
        # full demand while QC passed less), never a line edited by hand.
        for picking in self:
            if picking.picking_type_code != 'incoming' or picking.x_gate_entry_state != 'ready':
                continue
            for move in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                rounding = move.product_uom.rounding
                reserved = sum(move.move_line_ids.mapped('quantity'))
                if (
                    float_compare(reserved, move.product_uom_qty, precision_rounding=rounding) == 0
                    and float_compare(move.x_qty_qc_passed, reserved, precision_rounding=rounding) < 0
                ):
                    picking._set_move_done_qty(move, move.x_qty_qc_passed)

        if self and all(p.picking_type_code == 'incoming' for p in self):
            if self.env.context.get('skip_qc_wizard'):
                # QC routing (auto-route / the routing wizard): the QC items are
                # held back as a backorder on purpose, so Odoo must create it
                # without asking.
                result = super(StockPicking, self.with_context(skip_backorder=True)).button_validate()
            else:
                # Final validation of a receipt: the quantity entered as
                # Received is what is posted, and a shortfall against the
                # ordered quantity does NOT create a backorder or a new GRN.
                # The short remainder is cancelled on this receipt; the PO line
                # keeps ordered vs received, so "To Receive" on the PO shows
                # what is still to come and the user makes another GRN when it
                # arrives. (Receipt status of the PO is worked out from the
                # quantities — see purchase_order.py — so a partial receipt no
                # longer reads as fully received.)
                result = super(StockPicking, self.with_context(
                    skip_backorder=True,
                    picking_ids_not_to_backorder=self.ids,
                )).button_validate()
        else:
            result = super().button_validate()

        # Post-validation hooks — run only for records that are now 'done'
        for picking in self:
            if picking.state != 'done':
                continue

            # --- Consolidated/urgent Issue to Production: the picking's own
            #     stock moves are hand-built by consolidated_pi_generator.py —
            #     aggregated quantities across many MOs — with no push/pull
            #     link back to any MO's own move_raw_ids (unlike Odoo's normal
            #     auto-generated PBM picking, which action_confirm() on
            #     mrp.production cancels in favour of this one). Validating it
            #     correctly moves stock Store -> Production WIP, but nothing
            #     else ever re-triggers reservation on the linked MOs' raw
            #     moves, so they consume nothing on Mark Done and the issued
            #     stock just accumulates in Production WIP. Re-assign them now
            #     that the components are actually available there. sudo():
            #     this is system bookkeeping on the MO, not something the
            #     validating user (e.g. Amit, Store — no manufacturing access)
            #     needs rights for; without sudo() this reservation call hits
            #     mrp.workorder's ACL (touched internally by MRP's own
            #     reservation-state recompute) and raises an AccessError.
            if picking.x_consolidated_mo_ids:
                picking.sudo().x_consolidated_mo_ids.mapped('move_raw_ids').filtered(
                    lambda m: m.state not in ('done', 'cancel')
                )._action_assign()

            # --- Issue 4: auto-create vendor bill for validated Gate Entry receipts ---
            if (
                gate_entry_ref
                and picking.picking_type_id == gate_entry_ref
                and hasattr(picking, 'purchase_id')
                and picking.purchase_id
            ):
                po = picking.purchase_id
                existing_draft_bill = po.invoice_ids.filtered(
                    lambda inv: inv.move_type == 'in_invoice' and inv.state == 'draft'
                )
                if not existing_draft_bill:
                    # NOTE: method name verified as action_create_invoice in Odoo 18 purchase
                    po.sudo().action_create_invoice()
                bill = po.invoice_ids.filtered(
                    lambda inv: inv.move_type == 'in_invoice' and inv.state == 'draft'
                )[:1]
                if bill:
                    update_vals = {}
                    if picking.x_vendor_invoice_number:
                        update_vals['ref'] = picking.x_vendor_invoice_number
                    if picking.x_vendor_invoice_date:
                        update_vals['invoice_date'] = picking.x_vendor_invoice_date
                    if update_vals:
                        bill.write(update_vals)

            # --- A PO line this receipt completed: close the receipts still
            #     waiting for it (the shortfall backorder / a second GRN) ---
            if picking.picking_type_code == 'incoming':
                picking._ego_close_completed_po_leftovers()

            # --- Issue 12: flag pending replacement if QC failures recorded ---
            if picking.picking_type_code == 'incoming':
                failed_qty = sum(
                    m.x_qty_qc_failed for m in picking.move_ids
                    if m.product_id.x_qc_required
                )
                if failed_qty > 0:
                    picking.x_pending_replacement_qty = failed_qty

            # --- Req 9: blacklist serial-tracked lots that failed inward QC ---
            # (serial-tracked lots are already blacklisted in action_gate_entry_approve_qc
            #  when lots are entered in the QC tab; this catches any remaining cases
            #  where move lines with lot_id and qty_done=0 slip through to validation)
            if picking.picking_type_code == 'incoming':
                for move in picking.move_ids:
                    if (
                        move.product_id.x_qc_required
                        and move.product_id.tracking == 'serial'
                        and move.x_qty_qc_failed > 0
                    ):
                        for ml in move.move_line_ids:
                            if ml.lot_id and not ml.qty_done:
                                ml.lot_id.sudo().x_blacklisted = True

            # --- Req 8: when outgoing delivery is validated for EGO-S1, push serial
            #     numbers into any already-created invoices for the same SO.
            #     This covers the case where the invoice was created (or proforma
            #     printed) before the delivery was validated.
            if picking.picking_type_code == 'outgoing':
                picking._update_invoice_serials_on_delivery()

            # --- Issue 9: notify Pratik + Prashant when Amit issues to Production ---
            if issue_type_ref and picking.picking_type_id == issue_type_ref:
                pratik = self.env.ref(
                    'elegomotors_setup.user_ego_pratik', raise_if_not_found=False
                )
                prashant = self.env.ref(
                    'elegomotors_setup.user_ego_prashant', raise_if_not_found=False
                )
                partner_ids = [
                    u.partner_id.id for u in [pratik, prashant]
                    if u and u.partner_id
                ]
                picking.message_post(
                    body=Markup(
                        f"Materials issued to Production by <b>{self.env.user.name}</b>. "
                        f"Production can now proceed for "
                        f"<b>{picking.origin or picking.name}</b>."
                    ),
                    partner_ids=partner_ids,
                    message_type='comment',
                    subtype_xmlid='mail.mt_comment',
                )

        return result

    def _update_invoice_serials_on_delivery(self):
        """Push EGO-S1 serial numbers into linked SO invoices immediately after delivery.

        Called when an outgoing picking is validated. Covers the case where
        the invoice/proforma was created before the delivery was validated.
        """
        self.ensure_one()
        ego_tmpl = self.env.ref(
            'elegomotors_setup.tmpl_ego_scooter', raise_if_not_found=False
        )
        if not ego_tmpl:
            return
        ego_lots = self.move_line_ids.filtered(
            lambda ml: ml.product_id.product_tmpl_id == ego_tmpl and ml.lot_id
        )
        if not ego_lots:
            return
        # Find the linked sale order
        sale = getattr(self, 'sale_id', False)
        if not sale and self.origin:
            sale = self.env['sale.order'].search(
                [('name', '=', self.origin)], limit=1
            )
        if not sale:
            return
        invoices = sale.invoice_ids.filtered(
            lambda inv: inv.move_type in ('out_invoice', 'out_refund')
        )
        for invoice in invoices:
            # Preferred: pull the store-scanned serials into x_assigned_lot_ids
            # (renders as Page 2 of the Tax Invoice). Legacy name-block
            # injection only when no delivery lots were found.
            if not invoice._sync_assigned_lots_from_deliveries():
                invoice.action_refresh_ego_serials()

    def action_open_delivery_bike_scan_wizard(self):
        """Amit scans the exact bikes being shipped on this delivery."""
        self.ensure_one()
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        has_bike_moves = any(
            m.product_id.product_tmpl_id in bike_tmpls and m.state not in ('done', 'cancel')
            for m in self.move_ids
        )
        if not has_bike_moves:
            raise UserError(
                'This delivery has no bike units to scan '
                '(no ElegoMotors bike products on it).'
            )
        wizard = self.env['elegomotors.delivery.bike.scan.wizard'].create({
            'picking_id': self.id,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': 'Scan Bike Serials — Outgoing Delivery',
            'res_model': 'elegomotors.delivery.bike.scan.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'views': [[False, 'form']],
            'target': 'new',
        }

    def _ego_complete_combo_accessories(self):
        """Ship each scanned bike's battery/charger with it.

        For every bike move with at least one unit scanned, the combo
        accessories tied to it (battery cells, charger) are completed in the
        same proportion: all of them when every unit is scanned, and for a
        line of several bikes with only some scanned, that share of them (one
        bike of two ships its own 5 cells and 1 charger; the rest stays in the
        backorder with the unscanned bike). Before, a line was completed only
        when EVERY unit on it was scanned, so one bike of two left all of its
        accessories behind (EGO-SO-00493, 00495, ...). Quantities are whole
        units. Serial/lot-tracked accessories are left alone — none exist
        among today's battery/charger kit parts, and forcing a lot choice isn't
        safe to guess."""
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        MoveLine = self.env['stock.move.line']
        for picking in self:
            if picking.picking_type_code != 'outgoing':
                continue
            for bike_move in picking.move_ids.filtered(
                lambda m: m.product_id.product_tmpl_id in bike_tmpls
                and m.state not in ('done', 'cancel')
            ):
                demand = max(1, int(bike_move.product_uom_qty))
                scanned = len(bike_move.move_line_ids.filtered(lambda ml: ml.qty_done > 0))
                if not scanned:
                    # Nothing of this bike is scanned: its own components stay
                    # untouched for the backorder.
                    continue
                share = min(scanned, demand) / demand
                for move in picking._combo_accessory_moves(bike_move):
                    if move.product_id.tracking != 'none':
                        continue
                    target = move.product_uom_qty * share
                    if share < 1.0:
                        target = math.floor(target + 1e-6)
                    remaining = target - sum(move.move_line_ids.mapped('qty_done'))
                    if remaining <= 0.0001:
                        continue
                    if move.move_line_ids:
                        move.move_line_ids[0].qty_done += remaining
                    else:
                        MoveLine.create({
                            'move_id': move.id,
                            'picking_id': picking.id,
                            'product_id': move.product_id.id,
                            'product_uom_id': move.product_uom.id,
                            'qty_done': remaining,
                            'location_id': move.location_id.id,
                            'location_dest_id': move.location_dest_id.id,
                        })

    def _combo_accessory_moves(self, bike_move):
        """The stock.move(s) on this picking representing the battery/
        charger/other combo accessories that were added alongside
        bike_move's originating Sales Order line — combo_price.py's
        action_add_combo() creates the bike, then its battery, then its
        charger sale.order.line in that sequence, each flagged
        x_is_combo_item=True except the bike itself. Grouped by SO line
        sequence: an accessory belongs to the nearest PRECEDING
        bike-template sale.order.line, which is how they were actually
        created (each combo-add is one bike line immediately followed by
        its own accessory lines, before the next bike's combo starts).

        A bike unit split off by Change Bike has no SO line of its own; its
        accessories are the moves explicitly tied to it through
        x_combo_bike_move_id. Otherwise returns an empty recordset if the
        bike move has no sale_line_id (e.g. a manually added move) —
        deliberately never guesses at a link that isn't really there.
        """
        self.ensure_one()
        open_moves = self.move_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
        # A Change Bike unit split off a multi-bike line carries its own
        # accessory moves, tied to it explicitly (x_combo_bike_move_id).
        own = open_moves.filtered(lambda m: m.x_combo_bike_move_id == bike_move)
        if not own and bike_move.x_change_bike_source_line_id:
            # Odoo puts the unshipped part of a partly shipped move into a
            # backorder as a NEW move, while the accessories split with it
            # still point at the original (now done) bike move: they belong
            # to this unit when that move was the same Change Bike unit
            # (same colour, same original SO line).
            own = open_moves.filtered(
                lambda m: m.x_combo_bike_move_id
                and m.x_combo_bike_move_id.state in ('done', 'cancel')
                and m.x_combo_bike_move_id.product_id == bike_move.product_id
                and m.x_combo_bike_move_id.x_change_bike_source_line_id
                == bike_move.x_change_bike_source_line_id)
        if own:
            return own
        bike_sale_line = getattr(bike_move, 'sale_line_id', False)
        if not bike_sale_line:
            return self.env['stock.move']
        order = bike_sale_line.order_id
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        accessory_so_lines = self.env['sale.order.line']
        started = False
        for line in order.order_line.sorted('sequence'):
            if line.id == bike_sale_line.id:
                started = True
                continue
            if not started:
                continue
            if line.product_id.product_tmpl_id in bike_tmpls:
                break  # the next bike's own combo starts here
            if line.x_is_combo_item:
                accessory_so_lines |= line
        if not accessory_so_lines:
            return self.env['stock.move']
        # Leave out accessories already handed to a split-off Change Bike
        # unit: same SO line, but they ship with that other bike move.
        return open_moves.filtered(
            lambda m: getattr(m, 'sale_line_id', False) in accessory_so_lines
            and not m.x_combo_bike_move_id
        )

    def _reduce_combo_accessories(self, bike_move, bike_qty_before, bike_units_removed):
        """Proportionally reduce the combo accessory moves (battery cells,
        charger, etc.) tied to bike_move by the same fraction its own
        demand is dropping by right now — e.g. removing 1 of 2 bikes on a
        line halves the associated battery/charger demand too. Uses the
        ratio between each accessory move and the bike move AS IT STOOD
        before this reduction (bike_qty_before), passed in explicitly by
        the caller rather than read fresh here, since by the time this
        runs the caller may already be mid-way through changing the bike
        move's own quantity.
        """
        self.ensure_one()
        if bike_units_removed <= 0 or bike_qty_before <= 0:
            return
        for acc_move in self._combo_accessory_moves(bike_move):
            per_bike_rate = acc_move.product_uom_qty / bike_qty_before
            reduction = per_bike_rate * bike_units_removed
            acc_move.product_uom_qty = max(0.0, acc_move.product_uom_qty - reduction)

    def _shift_combo_accessories(self, original_bike_move, original_bike_qty_before, units_shifted, new_bike_move=None):
        """Change Bike's accessory-sync: when `units_shifted` units move off
        original_bike_move onto a different colour (a same-model swap, so
        the battery/charger spec doesn't change, only which move's demand
        it should count against), give a proportional share of each combo
        accessory to a move for that same accessory product elsewhere on
        this picking — reusing an existing open move for it if one already
        exists (matching how the bike's own new-colour move is found/
        created in delivery_change_wizard.py), creating one otherwise.

        Uses the same per-unit-rate approach as _reduce_combo_accessories
        (and reduces the original the same way) so the two stay consistent
        when both act against the same original move in one session; unlike
        that method this one is only meaningful for Change Bike's SPLIT
        branch (a move going from >1 unit down by one) — the in-place branch
        (a move already down to exactly 1 unit swapping its whole product)
        doesn't change any move's sale_line_id, so the SAME accessory moves
        stay correctly tied to it with no quantity change needed at all.
        """
        self.ensure_one()
        if units_shifted <= 0 or original_bike_qty_before <= 0:
            return
        for acc_move in self._combo_accessory_moves(original_bike_move):
            per_bike_rate = acc_move.product_uom_qty / original_bike_qty_before
            shift_qty = per_bike_rate * units_shifted
            if shift_qty <= 0:
                continue
            acc_move.product_uom_qty = max(0.0, acc_move.product_uom_qty - shift_qty)
            if new_bike_move:
                # Only ever top up this same new bike's own accessory move
                # for the same SO line — never another order line's move
                # that happens to carry the same charger/cell product.
                target = self.move_ids.filtered(
                    lambda m: m.x_combo_bike_move_id == new_bike_move
                    and m.product_id == acc_move.product_id
                    and m.sale_line_id == acc_move.sale_line_id
                    and m.state not in ('done', 'cancel')
                )[:1]
            else:
                target = self.move_ids.filtered(
                    lambda m: m.product_id == acc_move.product_id
                    and m.id != acc_move.id
                    and m.state not in ('done', 'cancel')
                )[:1]
            if target:
                target.product_uom_qty += shift_qty
            else:
                vals = {
                    'name': acc_move.product_id.display_name,
                    'picking_id': self.id,
                    'product_id': acc_move.product_id.id,
                    'product_uom_qty': shift_qty,
                    'product_uom': acc_move.product_uom.id,
                    'location_id': acc_move.location_id.id,
                    'location_dest_id': acc_move.location_dest_id.id,
                    'picking_type_id': self.picking_type_id.id,
                    'company_id': self.company_id.id,
                    'state': 'confirmed',
                }
                if new_bike_move:
                    # Same product, same battery/charger SO line (and, for a
                    # battery pack, the same kit component): the cells and
                    # charger still belong to that order line, so they keep
                    # counting towards its Delivered quantity.
                    vals.update({
                        'x_combo_bike_move_id': new_bike_move.id,
                        'sale_line_id': acc_move.sale_line_id.id,
                        'group_id': acc_move.group_id.id,
                        'origin': acc_move.origin,
                        'partner_id': acc_move.partner_id.id,
                    })
                    if 'bom_line_id' in acc_move._fields:
                        vals['bom_line_id'] = acc_move.bom_line_id.id
                self.env['stock.move'].create(vals)

    def _sync_combo_sale_line_product(self, bike_move, new_product_id):
        """Change Bike's Sales-Order-side sync, for the simple/common case:
        the underlying SO line's own quantity covers EXACTLY this one unit
        (nothing else of it is still pending on a different picking or
        backorder) — safe to swap its product_id in place, at the SAME
        price_unit and tax (colour doesn't change what price was agreed),
        with NO quantity change at all. A plain product_id change never
        triggers Odoo's own automatic re-procurement (_action_launch_
        stock_rule only fires on a QUANTITY increase on a confirmed
        order line) — so this can never spawn a duplicate delivery move
        alongside the one delivery_change_wizard.py already manages
        directly. The linked battery/charger combo lines need no change
        either — they're still the same accessory regardless of the
        bike's colour.

        Previously Change Bike never touched the Sales Order at all, so
        invoicing (which follows SO lines' own product/price, not the
        delivery move directly) kept describing the OLD colour, and the
        swapped unit's battery/charger lost their ₹0/combo-included
        linkage — confirmed live: the bike ended up separately invoiced
        at its plain list price instead of staying at the agreed combo
        price, with the battery/charger billed apart from it too.

        Returns True if the swap was made, False if it was skipped as
        ambiguous (no sale_line_id, or the SO line covers more than just
        this delivery's unit) — the caller should flag those for manual
        review rather than assume they're fine.
        """
        self.ensure_one()
        bike_sale_line = getattr(bike_move, 'sale_line_id', False)
        if not bike_sale_line:
            _logger.info(
                'Change Bike SO-sync SKIPPED on %s: move %s (product %s) has '
                'no sale_line_id at all.',
                self.name, bike_move.id, bike_move.product_id.display_name,
            )
            return False
        if bike_sale_line.product_uom_qty != bike_move.product_uom_qty:
            _logger.info(
                'Change Bike SO-sync SKIPPED on %s: SO line %s (qty %s) does '
                'not match move %s (qty %s) — this SO line covers more than '
                'just this delivery.',
                self.name, bike_sale_line.id, bike_sale_line.product_uom_qty,
                bike_move.id, bike_move.product_uom_qty,
            )
            return False
        # Read fresh (Odoo declares it on 'state' only). Note sale_stock
        # also makes it False as soon as the line has any delivery move,
        # so on Odoo 18 this sync effectively never applies from a
        # delivery; it is kept for the case Odoo allows it.
        bike_sale_line.invalidate_recordset(['product_updatable'])
        if not bike_sale_line.product_updatable:
            # Odoo itself refuses a product change on this line: the order
            # is locked (Lock Confirmed Sales), or part of the line is
            # already delivered or invoiced under the old colour. Never
            # unlock or force it here: leave the SO alone and let the
            # caller flag it for Accounts, as before.
            _logger.info(
                'Change Bike SO-sync SKIPPED on %s: SO line %s is not '
                'updatable (locked %s, delivered %s, invoiced %s).',
                self.name, bike_sale_line.id, bike_sale_line.order_id.locked,
                bike_sale_line.qty_delivered, bike_sale_line.qty_invoiced,
            )
            return False
        new_product = self.env['product.product'].browse(new_product_id)
        _logger.info(
            'Change Bike SO-sync APPLYING on %s: SO line %s swapping product '
            '%s -> %s, keeping price_unit %s.',
            self.name, bike_sale_line.id, bike_sale_line.product_id.display_name,
            new_product.display_name, bike_sale_line.price_unit,
        )
        # price_unit, discount and taxes are computed from the product in
        # Odoo 18; write them back in the same call so the agreed combo
        # price stays exactly as it was.
        bike_sale_line.write({
            'product_id': new_product_id,
            'product_uom': new_product.uom_id.id,
            'name': new_product.display_name,
            'price_unit': bike_sale_line.price_unit,
            'discount': bike_sale_line.discount,
            'tax_id': [Command.set(bike_sale_line.tax_id.ids)],
        })
        return True

    def _flag_change_bike_pricing_review(self, bike_move, new_product):
        """Chatter note on the Sales Order (or, failing that, this picking)
        when a Change Bike swap couldn't be safely auto-synced to the
        underlying SO line — either it has no sale_line_id to work from,
        or (the multi-unit split case) its own quantity covers more than
        just this delivery's unit, which _sync_combo_sale_line_product()
        deliberately refuses to touch automatically. Without this, the
        mismatch would go completely unrepresented anywhere, and Accounts
        would only discover it at invoicing time.
        """
        self.ensure_one()
        bike_sale_line = getattr(bike_move, 'sale_line_id', False)
        target = bike_sale_line.order_id if bike_sale_line else self
        _logger.info(
            'Change Bike pricing review flagged on %s (posted to %s %s).',
            self.name, target._name, target.id,
        )
        target.message_post(
            body=Markup(
                f'<b>Change Bike pricing review needed:</b> a unit on delivery '
                f'<b>{self.name}</b> was changed to <b>{new_product.display_name}</b>, '
                f'but Odoo does not allow the Sales Order line itself to change '
                f'colour once it has a delivery. When the delivery is validated a '
                f'replacement line is added at the original line\'s agreed combo '
                f'price (a further note will confirm it). Please verify the '
                f'invoice before invoicing this unit.'
            ),
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

    def _recompute_bike_serials_scanned(self):
        """Shared completeness check: True once every bike unit demanded on
        this delivery has a genuinely scanned move line (qty_done > 0).
        Called after every individual scan (_scan_bike_unit) and after an
        Outgoing Delivery Change (reduced demand may now already be fully
        met by what's already scanned)."""
        self.ensure_one()
        if self.state == 'done':
            self.x_bike_serials_scanned = self._ego_shipped_bikes_all_serialised()
            return
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        bike_moves = self.move_ids.filtered(
            lambda m: m.product_id.product_tmpl_id in bike_tmpls and m.state not in ('done', 'cancel')
        )
        self.x_bike_serials_scanned = bool(bike_moves) and all(
            len(m.move_line_ids.filtered(lambda ml: ml.qty_done > 0)) >= max(1, int(m.product_uom_qty))
            for m in bike_moves
        )

    def _ego_shipped_bikes_all_serialised(self):
        """For a VALIDATED delivery: True when every bike unit that actually
        left on it carries its own serial line.

        Judged on the done moves, not the original demand. A delivery
        validated with only some units scanned splits: Odoo completes only
        the picked (= scanned) lines and moves the unscanned rest to a
        backorder, so the done moves are exactly what shipped. Judging the
        original demand instead (as the open-delivery check above does) left
        a partially validated delivery flagged "not scanned" forever, and its
        Sales Order could then never be invoiced (Connect E2E D9, SO 682)."""
        self.ensure_one()
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        done_bike_moves = self.move_ids.filtered(
            lambda m: m.product_id.product_tmpl_id in bike_tmpls and m.state == 'done'
        )
        return bool(done_bike_moves) and all(
            len(m.move_line_ids.filtered(lambda ml: ml.lot_id and ml.quantity > 0)) >= max(1, int(m.quantity))
            for m in done_bike_moves
        )

    def _ego_bike_serials_ok_for_invoice(self):
        """Invoice gate check for one delivery (sale.order._create_invoices).

        The stored flag, or - for a validated delivery that was split by a
        backorder before _action_done() below started setting the flag on
        validation - the units it actually shipped. The backorder-chain
        condition keeps deliveries validated before bike scanning existed
        (never split, never scanned) blocked exactly as before."""
        self.ensure_one()
        if self.x_bike_serials_scanned:
            return True
        return (
            self.state == 'done'
            and bool(self.backorder_ids or self.backorder_id)
            and self._ego_shipped_bikes_all_serialised()
        )

    def _action_done(self):
        """Set the scan flag on a delivery validated with only part of its
        demand scanned. button_validate only lets an outgoing bike delivery
        through once at least one unit is scanned, and Odoo then ships only
        the scanned lines (the rest go to a backorder) - so the flag must
        describe what shipped, not the pre-split demand. Not under sudo:
        the scan gate is skipped there, so validation proves no scan."""
        self._link_change_bike_replacement_lines()
        res = super()._action_done()
        if self.env.su:
            return res
        for picking in self.filtered(
            lambda p: p.picking_type_code == 'outgoing' and p.state == 'done'
            and not p.x_bike_serials_scanned
        ):
            if picking._ego_shipped_bikes_all_serialised():
                picking.x_bike_serials_scanned = True
        return res

    def _link_change_bike_replacement_lines(self):
        """Change Bike, on validation: give each changed bike that ships now
        a Sales Order line at the price agreed for the bike it replaces.

        Odoo (sale_stock) unlinks a delivery move from its SO line once its
        product (colour) no longer matches, and on validation adds a new line
        for it at the product's list price (or at the price of any other
        line of that colour), so the agreed combo price was lost. Here, just
        before Odoo would do that, the move is linked to a replacement line
        carrying the original line's exact unit price, discount and taxes.

        - Unlocked order: the move's ordered units also move from the
          original line to the replacement line, so the two lines together
          hold exactly the original quantity and value.
        - Locked order (or the original line could not drop below what it
          has delivered/invoiced): Odoo's lock is respected, the original
          line keeps its ordered quantity and Accounts gets a note. Bikes
          are invoiced on delivered quantity, so its undelivered unit is
          never billed.

        One replacement line per original line and colour: a later
        backorder reuses it, so nothing is created or billed twice. Only
        what is actually picked (scanned) in this validation counts, as
        only that ships (Odoo puts the rest on the backorder): a reserved
        but unscanned bike is not linked, no ordered unit moves and no note
        is posted until it ships. When part of a move ships, the remainder
        Odoo splits into the backorder keeps the replacement line, and its
        ordered unit moves when it ships.

        The agreed price is kept as a manually set price (Odoo 18:
        technical_price_unit holds the price Odoo would compute, price_unit
        the agreed one), so a later quantity edit does not reset it to the
        list price.
        """
        SaleLine = self.env['sale.order.line'].with_context(skip_procurement=True)
        for picking in self.filtered(lambda p: p.picking_type_code == 'outgoing' and p.sale_id):
            order = picking.sale_id
            for move in picking.move_ids.filtered(
                lambda m: m.x_change_bike_source_line_id
                and (not m.sale_line_id
                     or m.sale_line_id.x_replaces_line_id == m.x_change_bike_source_line_id)
                and m.state not in ('done', 'cancel')
                and m.picked
            ):
                source = move.x_change_bike_source_line_id
                if source.order_id != order:
                    continue
                shipped = move._get_picked_quantity()
                if float_compare(shipped, 0, precision_rounding=move.product_uom.rounding) <= 0:
                    continue
                if move.product_id == source.product_id:
                    # Changed back to the colour that was ordered.
                    move.sale_line_id = source
                    continue
                qty = move.product_uom._compute_quantity(shipped, source.product_uom)
                rounding = source.product_uom.rounding
                floor = max(source.qty_delivered, source.qty_invoiced)
                move_ordered = not order.locked and float_compare(
                    source.product_uom_qty - qty, floor, precision_rounding=rounding) >= 0
                replacement = move.sale_line_id or order.order_line.filtered(
                    lambda l: l.x_replaces_line_id == source and l.product_id == move.product_id)[:1]
                agreed = {
                    'price_unit': source.price_unit,
                    'discount': source.discount,
                }
                if not replacement:
                    replacement = SaleLine.create(dict(agreed, **{
                        'order_id': order.id,
                        'product_id': move.product_id.id,
                        'product_uom': source.product_uom.id,
                        'product_uom_qty': qty if move_ordered else 0.0,
                        'tax_id': [Command.set(source.tax_id.ids)],
                        'technical_price_unit': self._change_bike_computed_price(
                            order, move.product_id, source.product_uom, qty),
                        'x_replaces_line_id': source.id,
                        'sequence': max(order.order_line.mapped('sequence'), default=0) + 1,
                    }))
                elif move_ordered:
                    replacement.write(dict(agreed, product_uom_qty=replacement.product_uom_qty + qty))
                move.sale_line_id = replacement
                if move_ordered:
                    source.with_context(skip_procurement=True).write(dict(
                        agreed,
                        product_uom_qty=source.product_uom_qty - qty,
                        x_change_bike_moved_qty=source.x_change_bike_moved_qty + qty,
                    ))
                picking._post_change_bike_replacement_note(source, replacement, qty, move_ordered)

    def _change_bike_computed_price(self, order, product, uom, qty):
        """The unit price Odoo itself would give this product on this order
        (pricelist, fiscal position). Stored as the replacement line's
        technical_price_unit so Odoo treats the agreed price as manually set
        and keeps it when the ordered quantity is edited later."""
        return self.env['sale.order.line']._ego_odoo_price(order, product, uom, qty)

    def _post_change_bike_replacement_note(self, source, replacement, qty, moved):
        self.ensure_one()
        order = source.order_id
        price = format_amount(self.env, source.price_unit, order.currency_id)
        head = (
            f'<b>Change Bike on {self.name}:</b> {qty:g} x {replacement.product_id.display_name} '
            f'shipped in place of {source.product_id.display_name}. Replacement line added at the '
            f'agreed price of the original line: {price} per unit, discount {source.discount:g}%, '
            f'taxes {", ".join(source.tax_id.mapped("name")) or "none"}.'
        )
        if moved:
            body = (
                f'{head} {qty:g} ordered unit(s) moved from the original line (now ordered '
                f'{source.product_uom_qty:g}) to the replacement line (now ordered '
                f'{replacement.product_uom_qty:g}). The order total is unchanged.'
            )
        else:
            reason = ('the order is locked' if order.locked else
                      'the original line has already delivered/invoiced that many units')
            body = (
                f'<b>Accounts review needed:</b> {head} The ordered quantities were not changed '
                f'because {reason}: the original line ({source.product_id.display_name}) still '
                f'shows {source.product_uom_qty:g} ordered, including {qty:g} unit(s) that will '
                f'never be delivered, and the replacement line shows 0 ordered. Bikes are invoiced '
                f'on delivered quantity, so the undelivered unit(s) will not be invoiced. '
                f'If the order is unlocked to correct the quantities, re-check the unit '
                f'price of the original line afterwards: Odoo can reset it to the list '
                f'price when its quantity is edited (the replacement line keeps its price).'
            )
        order.message_post(body=Markup(body), message_type='comment',
                           subtype_xmlid='mail.mt_comment')

    def _scan_bike_unit(self, barcode):
        """Shared bike-serial scan matching/validation/assignment for an
        outgoing delivery — scan ANY bike serial and it is matched to
        whichever delivery line demands that exact model/colour, one unit
        at a time. Used by both the desktop "Scan Bike Serials" wizard
        (delivery_bike_scan_wizard.py) and the mobile Barcode app entry
        point (action_scan_bike_serial below) so every rejection rule
        (wrong model/colour, wrong location, blacklisted, already scanned
        here or on another delivery, over-quota) is written exactly once.

        Returns {'success': bool, 'message': str, 'lot': stock.lot recordset
        or empty}. 'lot' is set even on some failures so a caller can show
        which physical bike was scanned.
        """
        self.ensure_one()
        Lot = self.env['stock.lot']
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        barcode = (barcode or '').strip()
        if not barcode:
            return {'success': False, 'message': 'No serial number scanned.', 'lot': Lot}

        lot = Lot.search([('name', '=', barcode)], limit=1)
        if not lot or lot.product_id.product_tmpl_id not in bike_tmpls:
            return {
                'success': False,
                'message': f'Serial "{barcode}" not found or is not an Elego bike serial.',
                'lot': Lot,
            }

        label = lot.product_id.display_name
        # A delivery can carry SEVERAL moves for the same product (e.g. a
        # Change Bike split, or two SO lines of the same colour), so quota
        # is judged across all of them, and the scan lands on whichever
        # still has room — looking only at the first move rejected the unit
        # as "all already scanned" while a second move of that colour was
        # still unscanned.
        moves = self.move_ids.filtered(
            lambda m: m.product_id == lot.product_id and m.state not in ('done', 'cancel')
        )
        if not moves:
            return {
                'success': False,
                'message': f'{label} is not on this delivery — wrong model/colour for any line here.',
                'lot': lot,
            }

        # Odoo's automatic reservation can pre-populate lot_id on a move line
        # from whichever FG quant it happened to reserve — that's NOT a scan.
        # A line only counts as genuinely scanned once qty_done is set (which
        # only this method / a real "done" pick ever sets), never from
        # reservation alone. Checking lot_id here would falsely reject the
        # very first real scan whenever it happens to match what Odoo
        # auto-reserved.
        scanned_lines = moves.move_line_ids.filtered(lambda ml: ml.qty_done > 0)
        if lot in scanned_lines.mapped('lot_id'):
            return {
                'success': False,
                'message': f'Serial "{barcode}" is already scanned on this delivery.',
                'lot': lot,
            }
        demanded = sum(max(1, int(m.product_uom_qty)) for m in moves)
        move = moves.filtered(
            lambda m: len(m.move_line_ids.filtered(lambda ml: ml.qty_done > 0))
            < max(1, int(m.product_uom_qty))
        )[:1]
        if not move:
            return {
                'success': False,
                'message': f'All {label} units on this delivery are already scanned ({demanded}/{demanded}).',
                'lot': lot,
            }
        if lot.x_blacklisted:
            return {
                'success': False,
                'message': f'Serial "{barcode}" is BLACKLISTED (QC failed) — pick a different unit.',
                'lot': lot,
            }

        quant = None
        fg_location = self.env.ref(
            'elegomotors_setup.location_ego_fg', raise_if_not_found=False
        )
        if fg_location:
            quant = self.env['stock.quant'].search([
                ('lot_id', '=', lot.id),
                ('location_id', 'child_of', fg_location.id),
                ('quantity', '>', 0),
            ], limit=1)
            if not quant:
                return {
                    'success': False,
                    'message': f'Serial "{barcode}" is not currently available in Finished Goods (wrong location).',
                    'lot': lot,
                }

        # Same reasoning as the auto-reservation comment above: only a line
        # with qty_done > 0 on the OTHER delivery represents a real scan —
        # an unscanned auto-reserved placeholder there must not block this
        # delivery from claiming the physical unit it's actually scanning.
        # qty_done is a non-stored compatibility alias for the real stored
        # field (quantity) on this Odoo version, and it is only > 0 once the
        # line is picked. Searching 'qty_done' raises "Non-stored field ...
        # cannot be searched" (confirmed live), and searching 'quantity > 0'
        # alone also matches a mere RESERVATION (Check Availability fills
        # quantity for the bike it picked), which then blocked every other
        # delivery from scanning that serial ("already scanned on delivery
        # ...") even though nobody had scanned it. A real scan is quantity > 0
        # AND picked.
        other_ml = self.env['stock.move.line'].search([
            ('lot_id', '=', lot.id),
            ('picking_id', '!=', self.id),
            ('picking_id.picking_type_code', '=', 'outgoing'),
            ('quantity', '>', 0),
            ('picked', '=', True),
            ('state', 'not in', ('done', 'cancel')),
        ], limit=1)
        if other_ml:
            return {
                'success': False,
                'message': f'Serial "{barcode}" is already scanned on delivery {other_ml.picking_id.name}.',
                'lot': lot,
            }

        # Release any auto-reservation (never actually scanned, so not picked)
        # that another open delivery is still holding on this exact lot, so
        # this claim doesn't double-reserve the quant. That delivery simply
        # loses the reservation and gets its own bike when its serial is
        # scanned.
        self.env['stock.move.line'].search([
            ('lot_id', '=', lot.id),
            ('picking_id', '!=', self.id),
            ('picking_id.picking_type_code', '=', 'outgoing'),
            ('picked', '=', False),
            ('state', 'not in', ('done', 'cancel')),
        ]).unlink()

        # Same reasoning as above: pick a line by qty_done, not by lot_id —
        # an auto-reserved line's lot_id gets overwritten with whatever was
        # actually scanned, exactly like the wizard's own scan-only philosophy.
        target_ml = move.move_line_ids.filtered(lambda ml: ml.qty_done <= 0)[:1]
        if target_ml:
            target_ml.write({
                'lot_id': lot.id,
                'qty_done': 1,
                'location_id': quant.location_id.id if quant else move.location_id.id,
            })
        else:
            self.env['stock.move.line'].create({
                'move_id': move.id,
                'picking_id': self.id,
                'product_id': move.product_id.id,
                'product_uom_id': move.product_uom.id,
                'qty_done': 1,
                'lot_id': lot.id,
                'location_id': quant.location_id.id if quant else move.location_id.id,
                'location_dest_id': move.location_dest_id.id,
            })

        lot._create_pdi_check_results()
        lot.x_pdi_check_result_ids.filtered(lambda r: not r.picking_id).write({'picking_id': self.id})

        self._recompute_bike_serials_scanned()

        self.message_post(
            body=Markup(
                f"Bike serial scanned for shipment by <b>{self.env.user.name}</b>: "
                f"<b>{lot.name}</b> ({label})."
            ),
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )
        scanned_count = len(moves.move_line_ids.filtered(lambda ml: ml.qty_done > 0))
        return {
            'success': True,
            'message': f'{label}: {lot.name} scanned ({scanned_count}/{demanded}).',
            'lot': lot,
        }

    def action_scan_bike_serial(self, barcode):
        """Mobile Barcode app: a scan on the delivery's own scan screen that
        matches a bike serial is assigned directly, without needing the
        "Scan Bike Serials" wizard opened first. Thin wrapper over the
        shared _scan_bike_unit() — see that method for the actual matching/
        validation/assignment logic (also used by the desktop wizard).

        Returns {'handled': False} when the barcode isn't a recognised bike
        serial at all, so the caller falls back to normal barcode handling
        (product scan, etc). Otherwise returns {'handled': True, 'success':
        bool, 'message': str}.
        """
        self.ensure_one()
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        lot = self.env['stock.lot'].search([('name', '=', (barcode or '').strip())], limit=1)
        if not lot or lot.product_id.product_tmpl_id not in bike_tmpls:
            return {'handled': False}
        result = self._scan_bike_unit(barcode)
        return {'handled': True, 'success': result['success'], 'message': result['message']}

    def action_open_delivery_change_wizard(self):
        """Amit/Manohar: reduce quantity, replace a serial, or change the
        bike model/colour on this delivery before it's validated — every
        change requires a reason and is logged (Outgoing Delivery Changes)."""
        self.ensure_one()
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        has_bike_moves = any(
            m.product_id.product_tmpl_id in bike_tmpls and m.state not in ('done', 'cancel')
            for m in self.move_ids
        )
        if not has_bike_moves:
            raise UserError(
                'This delivery has no bike units to modify '
                '(no ElegoMotors bike products on it).'
            )
        wizard = self.env['elegomotors.delivery.change.wizard'].create({
            'picking_id': self.id,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': 'Modify Delivery — Outgoing',
            'res_model': 'elegomotors.delivery.change.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'views': [[False, 'form']],
            'target': 'new',
        }

    def action_export_qc_inward_report(self):
        """Download the Inward Material QC Report (xlsx) for the selected
        incoming receipts, or for every incoming receipt when nothing is
        selected (e.g. run straight from the Action menu)."""
        if self:
            domain = [('id', 'in', self.ids)]
        else:
            domain = [('picking_type_code', '=', 'incoming')]
        return {
            'type': 'ir.actions.act_url',
            'url': '/elegomotors/qc_report/inward/xlsx?domain=%s' % quote(json.dumps(domain)),
            'target': 'self',
        }
