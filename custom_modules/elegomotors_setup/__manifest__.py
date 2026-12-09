{
    'name': 'ElegoMotors Workflow Setup',
    'version': '18.0.175.0.0',
    'category': 'Manufacturing',
    'summary': 'ElegoMotors EV 2-wheeler end-to-end manufacturing workflow configuration',
    'description': """
        Configures the full ElegoMotors workflow:
        - CRM pipeline stages (Inquiry → Quotation → Sales Order → Won)
        - Inventory locations (Gate Entry, QC Inward, Store, Production, Quarantine, FG)
        - Stock operation types (Gate Entry Receipt, Inward QC Move, Production Issue, Delivery)
        - Manufacturing: single-assembly-point MO (no work-order routing steps)
        - QC control points: inward material inspection + post-production quality check
        - Company settings (INR currency, 2-level PO approval)
        - Security: Produce button restricted to Manufacturing Operator group
        - Security: Amit (Store) restricted to customer invoices only, prices read-only
        - Access Matrix: admin screen (Settings > Access Matrix) to grant/revoke any
          permission for any user, plus reusable Access Role templates
        - Direct Reporting: salesperson-facing bike-sales-by-dealer report
          (list + pivot, native Excel export)
        - Quotation form shows the customer's outstanding balance while quoting
        - India localization (l10n_in) for GST + INR chart of accounts
    """,
    'author': 'ElegoMotors',
    'depends': [
        'crm',
        'stock',
        'mrp',
        'purchase',
        'purchase_mrp',         # kit (phantom) PO lines explode on receipt, priced by cost share (CKD import kits)
        'sale_mrp',             # kit (phantom) SO lines count as delivered once their components ship (battery packs)
        'stock_landed_costs',   # landed cost: customs duty / charges added to received parts (Bill of Entry)
        'account',
        'sale_management',
        'base_automation',      # base.automation — workflow notification rules
        'hr',                   # HR: employee records (Srushti)
        'hr_attendance',        # Attendance: officer/manager tracking (Srushti)
        'hr_holidays',          # Time Off: leave management (Srushti)
        'quality',              # Community QC: quality.point / quality.check / quality.alert
        'l10n_in',              # India localization: GST taxes, INR chart of accounts
        'stock_barcode',        # Enterprise Barcode app — mobile "Scan Bike Serials" entry point
        # hr_payroll     — Enterprise-only; install separately if EE license is available
        # quality_control — Enterprise-only; Community quality module used instead
    ],
    'data': [
        # Security groups must load before users_data (groups referenced in user records)
        'security/groups.xml',
        'security/record_rules.xml',
        'security/ir.model.access.csv',
        'security/sale_mrp_access.xml',
        # store_billing_access.csv is kept on disk as a fallback reference but NOT loaded:
        # Amit retains account.group_account_invoice for model-level access (needed for
        # "Create Invoice" button on SO/Delivery). The ir.rule in record_rules.xml
        # restricts account.move records to out_invoice/out_refund at the ORM level.
        # Master data
        'data/crm_stages_data.xml',
        'data/stock_locations_data.xml',
        'data/stock_picking_types_data.xml',
        'data/stock_picking_types_fix.xml',
        'data/mrp_workcenters_data.xml',
        'data/company_config_data.xml',
        'data/bom_data.xml',
        'data/bom_data_fix.xml',            # deletes routing ops (noupdate=0, runs on upgrade)
        'data/product_variants_data.xml', # EGO-S1 color + side guards attribute setup; Req 2
        'data/product_models_data.xml',   # Elego 1.1, 1.2, 2.0+ templates + Battery Type variants
        'data/bom_data_new_models.xml',   # BOMs for the 3 new bike templates
        'data/bom_data_elego_11_by_color.xml', # Color-specific BOMs for Elego 1.1 (Red/White/Gray/Black)
        'data/bom_data_elego_12_by_color.xml', # Color-specific BOMs for Elego 1.2 (Red/White/Gray/Black)
        'data/bom_data_elego_20p_by_color.xml', # Color-specific BOMs for Elego 2.0+ (Red/White/Gray/Black)
        'data/pi_utils_data.xml',          # PI Section Header placeholder product
        'data/product_elego_30_data.xml',  # Elego 3.0 product template + serial sequence
        'data/product_elego_11_12_42ah_data.xml', # Elego 1.1 42Ah / Elego 1.2 42Ah product templates
        'data/bom_data_elego_11_42ah_by_color.xml', # Color-specific BOMs for Elego 1.1 42Ah
        'data/bom_data_elego_12_42ah_by_color.xml', # Color-specific BOMs for Elego 1.2 42Ah
        'data/purchase_ok_fix_bike_models.xml', # Enable purchase_ok for Kit Purchase mode
        'data/qc_required_components_data.xml', # Flag all bike BOM components as QC-required
        'data/gst_tax_data.xml',          # GST 5%/18% taxes + fiscal positions (MH intra/other inter)
        'data/bike_gst_fix.xml',          # Force 5% GST as the bike templates' default tax
        'data/sale_products_data.xml',    # Battery Pack + Side Guard accessory sale products
        'data/battery_kit_data.xml',      # Base battery cells + chargers + pack kit (phantom) BOMs
        'data/combo_price_data.xml',      # Bike combo dealer prices (July-2026 list)
        'data/users_data.xml',            # department users (loaded after groups)
        'data/access_role_data.xml',      # Access Role templates (Admin/Store Manager/Purchase/...)
        'data/quality_data.xml',         # QC control points: gate entry + FG receipt
        'data/qc_check_sheets_data.xml', # Charger + Battery QC check sheet templates
        'data/pdi_parameters_data.xml',  # PDI (Pre-Delivery Inspection) starter checklist
        'data/notification_rules.xml',   # automated workflow notifications
        'data/cron_daily_pi.xml',        # Daily consolidated PI generation cron job
        'data/finance_material_codes_data.xml', # Default materialCode per bike model (Finance API)
        'data/warranty_claim_sequence_data.xml', # Warranty Claim Number sequence (WC-YYMM-NNNN)
        'data/ego_bike_flag_seed_data.xml', # x_is_ego_bike/x_serial_prefix seed for the 7 pre-existing models
        'data/ckd_data.xml',                # CKD Kits product category + Bill of Entry sequence
        'data/bike_invoice_policy_seed_data.xml', # invoice_policy='delivery' on bikes + accessories; Outgoing Delivery Changes
        # View overrides (loaded last so base views exist)
        'views/account_move_views.xml',
        'views/mrp_production_views.xml',   # Post-production QC buttons on MO form; Issue 7+8
        'views/mrp_unbuild_views.xml',      # Serial-Number-Wise Bike Unbuild & Rebuild traceability
        'views/purchase_order_views.xml',   # Receive Products button restriction; Issues 2+3
        'views/purchase_bom_wizard_views.xml', # Load BOM Components wizard on PO form
        'views/sale_order_reject_wizard_views.xml', # Reject Sales Order wizard (mandatory reason)
        'views/sale_order_views.xml',
        'views/stock_lot_views.xml',        # Component Traceability tab + serial list columns; Issue 7
        'views/stock_picking_views.xml',    # Gate Entry QC flow + vendor invoice + QC columns; Issues 5/6/12/13
        'views/product_template_views.xml', # x_qc_required checkbox + QC parameters list
        'views/stock_picking_qc_wizard_views.xml',  # QC routing wizard form + action
        'views/batch_mo_wizard_views.xml',          # Batch MO creation wizard + menu entry; Req 2
        'views/bulk_barcode_wizard_views.xml',      # Bulk barcode scan wizard for multi-unit MO
        'views/invoice_bike_scan_wizard_views.xml', # Bike serial scan wizard for invoice assignment (admin fallback)
        'views/delivery_bike_scan_wizard_views.xml', # Store scans shipped bike serials on OUT delivery — Random/Multi-Unit Scanning
        'views/delivery_change_wizard_views.xml',   # Outgoing Delivery Changes: reduce qty / replace serial / change bike
        'views/delivery_change_log_report_views.xml', # Delivery Changes report: all changes across every delivery, one place
        'views/sales_return_wizard_views.xml',      # Sales Return: return bikes/accessories from a posted invoice
        'views/bike_traceability_views.xml',        # Bike Traceability search window + menu
        'views/quality_control_views.xml',          # Quality Control app: Inward/FG/PDI QC tabs + full report
        'views/quality_control_menu.xml',            # Quality Control app root menu + 4 tab menus
        'views/generate_pi_wizard_views.xml',       # Generate Daily PI wizard + menu entry
        'views/report_bike_serial_label.xml',       # 75x50mm bike serial label (TSC TTP-244 Pro)
        'views/global_scan_wizard_views.xml',       # Global Production Scan wizard + menu (FIFO MO closing)
        'views/report_invoice.xml',                 # ElegoMotors custom TAX INVOICE QWeb report
        'views/report_saleorder.xml',               # Quotation PDF (inherited base template): Sr.No/HSN columns
        'views/report_purchasequotation.xml',       # RFQ PDF (draft/sent/to-approve; inherited base template): Sr.No column
        'views/report_purchaseorder.xml',           # Confirmed PO PDF (separate template from RFQ above;
                                                     # inherited base template): Sr.No column
        'views/report_deliveryslip.xml',            # Delivery Slip PDF (inherited base template): Sr.No columns
                                                     # + delivery-address overlap fix
        'views/report_vendor_bill.xml',              # Vendor Bill PDF (inherited base template): Sr.No column
        'views/report_pickingoperations.xml',       # Picking Operations PDF (inherited base template): Sr.No column
                                                     # NOTE: shifts the existing Studio customization's column by one
        'views/report_external_layout.xml',         # Shared PDF header: widen company address column (fixes wrap)
        'views/report_elegomotors_quotation.xml',   # Fully custom Quotation PDF — bike combo "same box" merging;
                                                     # redirects the default Preview/Send/Print to this template
        'views/combo_price_views.xml',              # Bike Combo Prices config + Add Bike Combo wizard
        'views/res_partner_views.xml',              # Dealer Code (Finance API) on the Contact form
        'views/finance_api_views.xml',              # Finance API Clients + Request Log views/actions
        'views/finance_api_menu.xml',                # Finance API menu (Clients, Request Log)
        'views/warranty_policy_views.xml',          # Warranty Policy Rules (admin-configurable durations)
        'views/warranty_registration_views.xml',    # Warranty dashboard: Registrations list/form/search
        'views/warranty_claim_views.xml',           # Warranty Claims list/form + approval workflow
        'views/report_warranty_certificate.xml',    # Warranty Certificate PDF
        'views/warranty_api_views.xml',             # Warranty API Clients + Request Log views/actions
        'views/warranty_menu.xml',                   # Warranty menu (Registrations, Claims, Policy Rules, API)
        'views/new_bike_model_wizard_views.xml',    # New Bike Model wizard (product + BOM, no developer needed)
        'views/po_tracking_views.xml',              # All Purchase Order Tracking Report (+ Domestic/Import on the PO)
        'views/so_tracking_views.xml',               # All Sales Order Tracking Report (one row per SO) + Excel download
        'views/mo_tracking_views.xml',               # All Manufacturing Order Tracking Report + Excel download
        'views/ckd_kit_views.xml',                  # CKD kits: BoM approval, New CKD Kit wizard, PO reconciliation button
        'views/bill_of_entry_views.xml',            # Bill of Entry: customs duty + landed cost + Import IGST
        'views/ckd_reconciliation_views.xml',       # CKD cost and quantity reconciliation screen
        'data/fix_stale_user_groups_view.xml',      # refresh Odoo's cached Access Rights sub-view before we extend it below
        'views/access_matrix_views.xml',            # Access Matrix grid + Access Role templates + user form field
        'views/access_matrix_menu.xml',              # Access Matrix menu (admin-only)
        'views/direct_reporting_views.xml',         # Direct Reporting: bike sales by dealer (list + pivot)
        'views/direct_reporting_menu.xml',           # Direct Reporting menu (salesperson + managers)
    ],
    'assets': {
        'web.assets_backend': [
            'elegomotors_setup/static/src/js/barcode_beep_widget.js',
            'elegomotors_setup/static/src/js/product_configurator_layout.js',
            'elegomotors_setup/static/src/js/barcode_scan_bike_serials.js',
            'elegomotors_setup/static/src/xml/barcode_scan_bike_serials.xml',
            'elegomotors_setup/static/src/css/product_configurator.css',
            'elegomotors_setup/static/src/js/sno_list_renderer.js',
            'elegomotors_setup/static/src/xml/sno_list_renderer.xml',
        ],
    },
    'installable': True,
    'application': False,
    'auto_install': False,
    'license': 'LGPL-3',
    'post_init_hook': 'post_init_hook',
}
