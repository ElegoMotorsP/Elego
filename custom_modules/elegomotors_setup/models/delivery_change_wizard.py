# -*- coding: utf-8 -*-
"""Outgoing Delivery Changes — Amit (Store) / Manohar (Admin) only.

Lets an authorised user reduce a bike unit's quantity, replace its scanned
serial, or swap it for a different colour of the SAME bike model, on a
delivery that hasn't been validated yet — every change requires a reason
and is logged (elegomotors.delivery.change.log: who, when, what changed,
why).

Reduce Quantity permanently drops that unit's demand on this delivery (and
its scanned claim, if any) — the remaining units ship normally on
validation, with NO backorder created for the reduced unit. The Sales
Order's own ordered quantity is left untouched; only this delivery's own
demand shrinks.

Change Bike is deliberately scoped to variants of the same model
(product_tmpl_id) — swapping colour is allowed, swapping to a different
bike model entirely is not; that's a bigger change than this wizard is
meant for.
"""
from markupsafe import Markup
from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, UserError


class DeliveryChangeLog(models.Model):
    _name = 'elegomotors.delivery.change.log'
    _description = 'Outgoing Delivery Change Log'
    _order = 'create_date desc'

    picking_id = fields.Many2one(
        'stock.picking', string='Delivery', required=True,
        ondelete='cascade', index=True,
    )
    move_id = fields.Many2one('stock.move', string='Delivery Line', ondelete='set null')
    change_type = fields.Selection([
        ('reduce_qty', 'Reduce Quantity'),
        ('replace_serial', 'Replace Serial'),
        ('change_bike', 'Change Colour (same model)'),
    ], required=True)
    old_value = fields.Char(string='Before')
    new_value = fields.Char(string='After')
    reason = fields.Text(required=True)
    # For the "Delivery Changes" report (delivery_change_log_report_views.xml):
    # lets Amit/Manohar/Accounts trace a change straight to its Sales Order
    # and invoice(s) — "on which invoice or out order this kind of change
    # has done" — without hunting through each picking's own tab individually.
    sale_order_id = fields.Many2one(
        'sale.order', string='Sales Order', related='picking_id.sale_id', store=True, index=True,
    )
    invoice_ids = fields.Many2many(
        'account.move', string='Invoice(s)', compute='_compute_invoice_ids',
    )

    def _compute_invoice_ids(self):
        for log in self:
            log.invoice_ids = log.sale_order_id.invoice_ids if log.sale_order_id else False


class DeliveryChangeWizard(models.TransientModel):
    _name = 'elegomotors.delivery.change.wizard'
    _description = 'Modify Outgoing Delivery — Reduce Qty / Replace Serial / Change Bike'

    picking_id = fields.Many2one(
        'stock.picking', string='Delivery', required=True, readonly=True,
        ondelete='cascade',
    )
    line_ids = fields.One2many(
        'elegomotors.delivery.change.wizard.line', 'wizard_id',
        string='Bike Units',
    )
    # NOT required=True at the field level: the wizard record is created
    # (with reason still blank) the instant "Modify Delivery" is clicked,
    # before the user has typed anything — a field-level DB constraint would
    # make that half-formed record fail on the next unrelated ORM flush
    # (confirmed live: it surfaced as a "mandatory field" error when
    # clicking "Validate" on the delivery, not when opening this wizard).
    # The mandatory-reason rule is enforced correctly instead, in Python,
    # in action_apply() below, at the moment the user actually submits.
    reason = fields.Text(
        string='Reason for Change',
        help='Compulsory — recorded against every change made in this session, '
             'with your name and the current date/time.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records:
            if not rec.line_ids:
                rec._populate_lines()
        return records

    def _populate_lines(self):
        """One row per bike unit demanded on the delivery — already-scanned
        units show their serial, still-open slots show 'not yet scanned'."""
        self.ensure_one()
        bike_tmpls = self.env['mrp.production']._get_ego_templates()
        Line = self.env['elegomotors.delivery.change.wizard.line']
        for move in self.picking_id.move_ids.filtered(
            lambda m: m.state not in ('done', 'cancel') and m.product_id.product_tmpl_id in bike_tmpls
        ):
            demand = max(1, int(move.product_uom_qty))
            scanned = move.move_line_ids.filtered(lambda ml: ml.qty_done > 0 and ml.lot_id)
            for ml in scanned:
                Line.create({
                    'wizard_id': self.id,
                    'move_id': move.id,
                    'move_line_id': ml.id,
                    'lot_id': ml.lot_id.id,
                })
            for _ in range(demand - len(scanned)):
                Line.create({'wizard_id': self.id, 'move_id': move.id})

    def _check_delivery_change_access(self):
        # NOTE: deliberately NOT named _check_access — Odoo 18's ORM defines
        # its own internal hook of that exact name (models.py check_access()
        # calls self._check_access(operation)), and a same-named zero-arg
        # override on this model collides with it, raising a TypeError on
        # every create() (confirmed live: "takes 1 positional argument but
        # 2 were given").
        if (
            not self.env.su
            and self.env.uid != SUPERUSER_ID
            and not self.env.user.has_group('elegomotors_setup.group_delivery_change_operator')
        ):
            raise AccessError(
                'Only users with Delivery Change access can modify a delivery '
                'before validation. Ask Manohar (Admin) to grant this from '
                'Settings > Users.'
            )

    def action_apply(self):
        self.ensure_one()
        self._check_delivery_change_access()
        if not (self.reason or '').strip():
            raise UserError('A reason is required to modify this delivery.')
        active_lines = self.line_ids.filtered(lambda l: l.action != 'keep')
        if not active_lines:
            raise UserError('No changes selected — pick an action for at least one unit.')
        for line in active_lines:
            if line.action == 'change_bike' and not line.new_product_id:
                raise UserError(
                    f'Select a new colour for {line.product_display}.'
                )

        # Snapshot each touched move's demand BEFORE any of this call's
        # mutations, once per move — both the accessory-ratio math below
        # and the change_bike split-vs-in-place decision need the
        # session-start quantity, not the live (possibly already-mutated-
        # by-an-earlier-line-on-the-same-move) one, or a second line
        # touching the same multi-unit move would compute against a value
        # the first line already changed.
        original_qty_by_move = {}
        units_consumed_by_move = {}
        for line in active_lines:
            original_qty_by_move.setdefault(line.move_id.id, line.move_id.product_uom_qty)
            units_consumed_by_move.setdefault(line.move_id.id, 0)

        Log = self.env['elegomotors.delivery.change.log']
        for line in active_lines:
            move = line.move_id
            old_serial = line.lot_id.name if line.lot_id else '(not yet scanned)'
            move_qty_before = original_qty_by_move[move.id]
            units_already_consumed = units_consumed_by_move[move.id]

            if line.action == 'reduce_qty':
                # Ship the remaining units normally, no separate backorder:
                # drop the demand for this specific unit permanently (not
                # just its scanned claim), so qty_done stays matched to
                # product_uom_qty and the delivery validates straight
                # through for whatever remains. The unit dropping off this
                # delivery no longer needs its share of the combo's
                # battery/charger either — reduce those proportionally,
                # using the move's ORIGINAL (pre-this-call) quantity as the
                # per-unit rate so repeated reduce_qty lines on the same
                # move each subtract a consistent share rather than a
                # shrinking one.
                if line.move_line_id:
                    line.move_line_id.unlink()
                move.product_uom_qty = max(0, move.product_uom_qty - 1)
                self.picking_id._reduce_combo_accessories(move, move_qty_before, 1)
                units_consumed_by_move[move.id] = units_already_consumed + 1
                Log.create({
                    'picking_id': self.picking_id.id, 'move_id': move.id,
                    'change_type': 'reduce_qty',
                    'old_value': f'{old_serial} — {move.product_uom_qty + 1:.0f} {move.product_id.display_name} demanded',
                    'new_value': f'{move.product_uom_qty:.0f} {move.product_id.display_name} demanded — not shipped, no backorder',
                    'reason': self.reason,
                })

            elif line.action == 'replace_serial':
                if line.move_line_id:
                    line.move_line_id.unlink()
                Log.create({
                    'picking_id': self.picking_id.id, 'move_id': move.id,
                    'change_type': 'replace_serial',
                    'old_value': old_serial,
                    'new_value': '(pending re-scan)',
                    'reason': self.reason,
                })

            elif line.action == 'change_bike':
                old_label = f'{move.product_id.display_name} ({old_serial})'
                if line.move_line_id:
                    line.move_line_id.unlink()
                units_remaining_before_this = move_qty_before - units_already_consumed
                units_consumed_by_move[move.id] = units_already_consumed + 1
                # The SO line this unit was ordered on (kept through earlier
                # changes): its agreed combo price is applied to the
                # replacement line on validation.
                source_line = move.sale_line_id or move.x_change_bike_source_line_id
                if units_remaining_before_this <= 1:
                    # Common case: this move demands exactly this one unit —
                    # swap its product in place, on the SAME move record, so
                    # it stays on the same row/position in the list instead
                    # of zeroing out to 0 and a new line appearing at the
                    # bottom (confirmed live: that was confusing — "should
                    # have taken the same line" as before, just updated).
                    #
                    # Sync the Sales Order line FIRST, while the move is
                    # still linked to it. Odoo's own sale_stock
                    # StockMove.write() unlinks a move from its SO line
                    # (sale_line_id = False) the moment the move's product
                    # differs from the line's; swapping the move first
                    # therefore always cut the link before the sync could
                    # see it, so the SO line kept the old colour and the
                    # unit's battery/charger were never completed with it.
                    # With the line already on the new colour, the move
                    # write below matches it and the link stays.
                    synced = self.picking_id._sync_combo_sale_line_product(
                        move, line.new_product_id.id
                    )
                    if not synced:
                        # The move is about to lose its SO link (see above).
                        # Tie its battery/charger moves to it first, while
                        # the link still finds them, so they keep shipping
                        # with this bike (they keep their own SO lines).
                        accessories = self.picking_id._combo_accessory_moves(move)
                        accessories.filtered(lambda m: not m.x_combo_bike_move_id).write(
                            {'x_combo_bike_move_id': move.id})
                    move.write({
                        'product_id': line.new_product_id.id,
                        'product_uom': line.new_product_id.uom_id.id,
                        'name': line.new_product_id.display_name,
                    })
                    # move.write() above only touches the stock.move record —
                    # any move_line Odoo's own auto-reservation had already
                    # created against the OLD product (unscanned, qty_done<=0)
                    # keeps that stale product_id, since move_line.product_id
                    # isn't a related/computed field that follows its move.
                    # Scanning the NEW variant's serial then lands on that
                    # stale line and trips Odoo's own core constraint — "The
                    # Lot/Serial number (...) is linked to another product."
                    # — confirmed live. Safe to drop: qty_done<=0 means
                    # nothing real was ever scanned onto it, and
                    # _scan_bike_unit() creates a fresh line (correctly
                    # carrying the new product) if none is found.
                    move.move_line_ids.filtered(lambda ml: ml.qty_done <= 0).unlink()
                    if not move.sale_line_id and source_line:
                        move.x_change_bike_source_line_id = source_line
                    # The SO line sync above keeps the line (and its combo
                    # pricing) following the swap — safe only because the
                    # SO line covers exactly this one unit and nothing of
                    # it is delivered or invoiced yet (the method checks):
                    # a plain product swap, no quantity change, so Odoo's
                    # re-procurement never runs. Otherwise the move loses
                    # its SO link as before and Accounts is asked to review.
                    if not synced:
                        self.picking_id._flag_change_bike_pricing_review(
                            move, line.new_product_id
                        )
                else:
                    # This move demands MORE than one unit and only this
                    # single unit is changing colour — the other units on it
                    # must stay the original variant, so an in-place product
                    # swap isn't valid here (one move = one product). Split
                    # instead: this move's demand drops by 1, and the changed
                    # unit joins (or starts) a separate move for the new
                    # colour, same as before. The unit's colour changed, not
                    # its model, so it still needs the same battery/charger —
                    # shift that unit's proportional share from the original
                    # colour's accessory moves to the new colour's (same rate
                    # _reduce_combo_accessories uses for Reduce Quantity).
                    move.product_uom_qty = max(0, move.product_uom_qty - 1)
                    # Reuse only a move this wizard split off earlier (no SO
                    # line of its own). A move of the new colour that belongs
                    # to another Sales Order line must not be topped up: that
                    # line would then count one bike more than it ordered.
                    new_move = self.picking_id.move_ids.filtered(
                        lambda m: m.product_id == line.new_product_id
                        and m.state not in ('done', 'cancel')
                        and not m.sale_line_id
                        and m.x_change_bike_source_line_id == source_line
                    )[:1]
                    if new_move:
                        new_move.product_uom_qty += 1
                    else:
                        new_move = self.env['stock.move'].create({
                            'name': line.new_product_id.display_name,
                            'picking_id': self.picking_id.id,
                            'product_id': line.new_product_id.id,
                            'product_uom_qty': 1,
                            'product_uom': line.new_product_id.uom_id.id,
                            'location_id': move.location_id.id,
                            'location_dest_id': move.location_dest_id.id,
                            'picking_type_id': self.picking_id.picking_type_id.id,
                            'company_id': self.picking_id.company_id.id,
                            'state': 'confirmed',
                            'x_change_bike_source_line_id': source_line.id,
                        })
                    self.picking_id._shift_combo_accessories(move, move_qty_before, 1, new_bike_move=new_move)
                    # Splitting a single unit's colour off a multi-unit line
                    # would need the underlying SO line split too (part of
                    # its quantity stays the old colour, part moves to the
                    # new one) — deliberately not automated here, unlike the
                    # in-place case above, since a quantity change on a
                    # confirmed SO line can trigger Odoo's own automatic
                    # re-procurement and risk spawning a duplicate delivery
                    # move alongside the one this wizard already manages
                    # directly. Flagged for Accounts to handle manually
                    # instead of silently going unrepresented on the order.
                    self.picking_id._flag_change_bike_pricing_review(
                        move, line.new_product_id
                    )
                Log.create({
                    'picking_id': self.picking_id.id, 'move_id': move.id,
                    'change_type': 'change_bike',
                    'old_value': old_label,
                    'new_value': line.new_product_id.display_name,
                    'reason': self.reason,
                })

        self.picking_id._recompute_bike_serials_scanned()
        self.picking_id.message_post(
            body=Markup(
                f"Delivery modified by <b>{self.env.user.name}</b> "
                f"({len(active_lines)} change(s)). Reason: {self.reason}"
            ),
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )
        return {'type': 'ir.actions.act_window_close'}


class DeliveryChangeWizardLine(models.TransientModel):
    _name = 'elegomotors.delivery.change.wizard.line'
    _description = 'Delivery Change Wizard Line'
    _order = 'move_id, id'

    wizard_id = fields.Many2one(
        'elegomotors.delivery.change.wizard', required=True, ondelete='cascade',
    )
    move_id = fields.Many2one('stock.move', required=True, readonly=True)
    move_line_id = fields.Many2one('stock.move.line', readonly=True)
    lot_id = fields.Many2one('stock.lot', string='Current Serial', readonly=True)
    product_display = fields.Char(compute='_compute_product_display')
    action = fields.Selection([
        ('keep', 'Keep as-is'),
        # 'reduce_qty' deliberately removed from the selectable options here
        # (per explicit request) — action_apply()'s handling for it is left
        # in place, inert, since no UI path can set it any more; existing
        # elegomotors.delivery.change.log rows with change_type='reduce_qty'
        # still render correctly (that field's own selection is untouched).
        ('replace_serial', 'Replace Serial (re-scan a different unit)'),
        ('change_bike', 'Change Colour (same model)'),
    ], default='keep', required=True)
    # Change Bike is scoped to the SAME model — only lets you swap the colour
    # variant, never jump to a different bike model entirely (that's a bigger
    # change than this wizard is meant for).
    current_tmpl_id = fields.Many2one(
        'product.template', compute='_compute_current_tmpl_id',
    )
    new_product_id = fields.Many2one(
        'product.product', string='New Colour Variant',
        domain="[('product_tmpl_id', '=', current_tmpl_id)]",
    )

    @api.depends('move_id')
    def _compute_current_tmpl_id(self):
        for line in self:
            line.current_tmpl_id = line.move_id.product_id.product_tmpl_id.id

    @api.depends('move_id', 'lot_id')
    def _compute_product_display(self):
        for line in self:
            base = line.move_id.product_id.display_name or ''
            line.product_display = f'{base} — {line.lot_id.name}' if line.lot_id else f'{base} (not yet scanned)'
