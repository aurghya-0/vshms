"""Which branches receive each syncable table's rows (docs/SYNC.md, "What each branch receives").

``HOSPITAL`` tables reach every computer of the hospital. ``BRANCH`` tables reach only the
computers of the branch that made the row (its ``site_id``): one branch's stores and stock are
not another's. A test checks every syncable table is listed here, so a new table needs a choice.

The branch set must be closed: no hospital-wide table may point (by foreign key) at a
branch-only one, or other branches couldn't store the hospital-wide row. That is why beds,
wards and OPD tokens are hospital-wide (bed moves and invoices point at them); the screens that
list them should show the user's own branch.
"""

HOSPITAL = "hospital"
BRANCH = "branch"

SCOPE: dict[str, str] = {
    # people, access and settings
    "core_audit_event": HOSPITAL,  # also the off-site copy of every computer's audit log
    "core_module_change": HOSPITAL,
    "core_module_setting": HOSPITAL,
    "core_role": HOSPITAL,
    "core_role_permission": HOSPITAL,
    "core_user": HOSPITAL,
    "core_user_role": HOSPITAL,
    # masters
    "master_department": HOSPITAL,
    "master_practitioner": HOSPITAL,
    "billing_service_rate": HOSPITAL,
    "stock_item": HOSPITAL,  # the medicine and consumables catalogue
    "stock_supplier": HOSPITAL,
    # patients, OPD and billing
    "patient": HOSPITAL,
    "opd_queue_token": HOSPITAL,
    "opd_triage": HOSPITAL,
    "opd_consult": HOSPITAL,
    "opd_rx_line": HOSPITAL,
    "billing_invoice": HOSPITAL,
    "billing_invoice_line": HOSPITAL,
    "billing_invoice_void": HOSPITAL,
    "billing_payment": HOSPITAL,
    "billing_day_closing": HOSPITAL,  # a manager anywhere sees every computer's closing
    "print_style": HOSPITAL,  # header colour and report style on printouts
    "upi_payee": HOSPITAL,  # the UPI ID for the payment QR on bills
    "opd_revisit_policy": HOSPITAL,  # days a revisit to the same doctor is free
    "billing_closing_policy": HOSPITAL,  # when the day ends, and manual or automatic closing
    # IPD bills from the tariff card (no wards or beds)
    "tariff_room": HOSPITAL,
    "tariff_charge": HOSPITAL,
    "tariff_room_rate": HOSPITAL,
    "tariff_stay_bill": HOSPITAL,
    "tariff_stay_move": HOSPITAL,
    # IPD
    "ipd_policy": HOSPITAL,
    "ipd_ward": HOSPITAL,
    "ipd_bed_category": HOSPITAL,
    "ipd_bed": HOSPITAL,
    "ipd_admission": HOSPITAL,
    "ipd_bed_move": HOSPITAL,
    "ipd_charge": HOSPITAL,
    "ipd_bill": HOSPITAL,
    "ipd_bill_line": HOSPITAL,
    "ipd_receipt": HOSPITAL,
    "ipd_clearance": HOSPITAL,
    "ipd_discharge": HOSPITAL,
    "ipd_void": HOSPITAL,
    # nursing
    "nursing_policy": HOSPITAL,
    "nursing_shift": HOSPITAL,
    "nursing_spo2_scale": HOSPITAL,
    "nursing_vitals": HOSPITAL,
    "nursing_note": HOSPITAL,
    "nursing_fluid": HOSPITAL,
    "nursing_handover": HOSPITAL,
    "nursing_drug_order": HOSPITAL,
    "nursing_drug_stop": HOSPITAL,
    "nursing_dose": HOSPITAL,
    "nursing_void": HOSPITAL,
    # stock and pharmacy: each branch's own
    "stock_store": BRANCH,
    "stock_batch": BRANCH,
    "stock_movement": BRANCH,
    "stock_grn": BRANCH,
    "stock_grn_line": BRANCH,
    "stock_indent": BRANCH,
    "stock_indent_line": BRANCH,
    "stock_indent_event": BRANCH,
    "stock_purchase_order": BRANCH,
    "stock_purchase_order_line": BRANCH,
    "stock_purchase_order_event": BRANCH,
    "pharmacy_register_entry": BRANCH,
}


def receives(table: str, row_site: str, my_site: str) -> bool:
    """Whether this computer (of branch ``my_site``) keeps a row of ``table`` from ``row_site``."""
    return SCOPE.get(table) == HOSPITAL or row_site == my_site
