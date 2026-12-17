"""Server-side submit rules. The browser runs the same checks for live feedback,
but this is what actually decides whether a PR can be saved."""
from __future__ import annotations

import re
from datetime import date

from backend.fields import FIELDS, GST_KEYS, NUMBER_KEYS
from backend.validators import VALIDATORS, normalize_phone

VENDOR_KEYS = ["vendor_name", "pan", "responsible_department", "address", "address_2", "city", "post_code",
               "country_region_code", "phone_no", "email", "gen_bus_posting_group", "vendor_posting_group",
               "partner_type", "vendor_no"]
BANK_KEYS = {"bank_code": "code", "bank_account_no": "bank_account_no", "ifsc_code": "ifsc_code",
             "account_holder_name": "account_holder_name", "bank_branch_no": "bank_branch_no",
             "bank_address": "bank_address", "account_holder_email": "account_holder_email"}
PR_KEYS = {"pr_vendor_name": "vendor_name", "pr_vendor_address": "vendor_address",
           "pr_vendor_contact": "vendor_contact", "responsible_department_general": "responsible_department_general",
           "amount": "amount", "invoice_number": "invoice_number", "invoice_date": "invoice_date",
           "gst_number": "gst_number", "gst_rate": "gst_rate", "gst_amount": "gst_amount", "purpose": "purpose",
           "program_code": "program_code", "sub_program_code": "sub_program_code",
           "responsible_department_invoice": "responsible_department_invoice",
           "beneficiary_department": "beneficiary_department", "ship_to_location": "ship_to_location",
           "pay_to": "pay_to",
           "requester_name": "requester_name", "requester_email": "requester_email",
           # PR Details
           "pr_type": "pr_type", "budget_line_no": "budget_line_no",
           "pr_preferred_bank_account": "preferred_bank_account", "purchase_request_amount": "purchase_request_amount",
           "payment_terms": "payment_terms", "start_date": "start_date", "end_date": "end_date",
           "expense_type": "expense_type", "service_delivered": "service_delivered",
           "service_delivered_remark": "service_delivered_remark",
           "invoice_received_date": "invoice_received_date", "included_in_budget": "included_in_budget",
           "budget_period": "budget_period", "payment_nature": "payment_nature",
           # Required PO Details
           "po_line_type": "po_line_type", "gl_account_no": "gl_account_no", "po_description": "po_description",
           "po_location_code": "po_location_code", "quantity": "quantity",
           "line_amount_excl_vat": "line_amount_excl_vat", "gst_group_code": "gst_group_code",
           "gst_group_type": "gst_group_type",
           # Tax Information
           "gst_vendor_type": "gst_vendor_type"}


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def month_of(iso: str) -> str:
    try:
        return MONTHS[date.fromisoformat(iso).month - 1]
    except (TypeError, ValueError):
        return ""


def vendor_full_address(v: dict) -> str:
    parts = [v.get("address"), v.get("address_2"), v.get("city"), v.get("post_code")]
    return ", ".join(p for p in parts if p)


def build_submission(form: dict, field_meta: dict, settings: dict, aadhaar_last4: str | None):
    """Return (payload, errors). errors is {field_key: message}; payload is None if any."""
    errors: dict[str, str] = {}
    v = {f["key"]: re.sub(r"\s+", " ", str(form.get(f["key"]) or "")).strip() for f in FIELDS}

    for f in FIELDS:
        if f.get("upper"):
            v[f["key"]] = v[f["key"]].upper().replace(" ", "")
    v["phone_no"] = normalize_phone(v["phone_no"])
    v["bank_account_no"] = v["bank_account_no"].replace(" ", "")
    for k in NUMBER_KEYS:
        v[k] = v[k].replace(",", "")

    # fixed fields: pre-filled from settings; the user may edit them. Blank -> default.
    edited_presets = {}
    for f in FIELDS:
        if f["source"] == "preset":
            default = settings.get(f["preset"], "")
            if not v[f["key"]]:
                v[f["key"]] = default
            elif v[f["key"]] != default:
                edited_presets[f["key"]] = {"source": "preset-edited", "default": default}

    # automatic fields (derived / copied): the user may overwrite them; blank -> automatic value
    # In order: later rules read the final value of earlier ones.
    # Partner Type is not here: it is read from the invoice (Company / Individual) and chosen on the form.
    auto = [
        ("pr_vendor_name", lambda: v["vendor_name"]),
        ("pr_vendor_address", lambda: vendor_full_address(v)),
        ("pr_vendor_contact", lambda: " / ".join(p for p in (v["phone_no"], v["email"]) if p)),
        ("account_holder_email", lambda: v["email"]),
        ("preferred_bank_account", lambda: v["bank_code"] or v["bank_account_no"]),
        ("pr_preferred_bank_account", lambda: v["preferred_bank_account"]),
        ("purchase_request_amount", lambda: v["amount"]),
        ("line_amount_excl_vat", lambda: v["amount"]),
        # from Partner Type (Company -> Registered, Individual -> Unregistered, via settings);
        # if Partner Type is not set yet, from the invoice: a GST number means Registered
        ("gst_vendor_type", lambda: settings.get(f"gst_vendor_type.{v['partner_type']}", "")
            or ("Registered" if v["gst_number"] else "Unregistered")),
        ("payment_terms", lambda: settings.get(f"payment_terms.{v['pr_type']}", "") if v["pr_type"] else ""),
        ("invoice_received_date", lambda: v["invoice_date"]),
        ("budget_period", lambda: month_of(v["invoice_date"])),
    ]
    for key, rule in auto:
        value = rule()
        if not v[key]:
            v[key] = value
        elif value and v[key] != value:
            edited_presets[key] = {"source": "edited", "auto": value}

    # GST number / rate / amount: required for a Registered vendor, not needed for an Unregistered one
    registered = v["gst_vendor_type"] == "Registered"
    for f in FIELDS:
        key, val = f["key"], v[f["key"]]
        required = f["required"] is True or (f["required"] == "gst" and registered)
        if key in errors:
            continue
        if required and not val:
            errors[key] = "Required for a Registered vendor" if f["required"] == "gst" else "Required"
        elif val and f.get("validator") and not VALIDATORS[f["validator"]][0](val):
            errors[key] = VALIDATORS[f["validator"]][1]
        elif val and f.get("options") and val not in f["options"]:
            errors[key] = "Choose one of: " + ", ".join(f["options"])
        elif val and f.get("maxlength") and len(val) > f["maxlength"]:
            errors[key] = f"At most {f['maxlength']} characters"

    if "start_date" not in errors and "end_date" not in errors and v["end_date"] < v["start_date"]:
        errors["end_date"] = "End Date must be on or after the Start Date"
    if "invoice_received_date" not in errors and "invoice_date" not in errors \
            and v["invoice_received_date"] < v["invoice_date"]:
        errors["invoice_received_date"] = "Received date cannot be before the invoice date"

    # low-confidence OCR values must be confirmed (or edited) by the user
    threshold = float(settings.get("ocr.confidence_threshold", "0.85"))
    clean_meta = {}
    for key, m in (field_meta or {}).items():
        if key not in v or not isinstance(m, dict):
            continue
        src = str(m.get("source", ""))
        conf = m.get("confidence")
        confirmed = bool(m.get("confirmed"))
        clean_meta[key] = {"source": src, "confidence": conf, "confirmed": confirmed}
        if src.startswith("ocr") and isinstance(conf, (int, float)) and conf < threshold \
                and not confirmed and v[key] and key not in errors:
            errors[key] = "Low-confidence OCR value — please confirm it"

    if not (aadhaar_last4 and re.fullmatch(r"\d{4}", aadhaar_last4)):
        errors["aadhaar"] = "Upload the Aadhaar so its last 4 digits can be read"

    if errors:
        return None, errors

    clean_meta.update(edited_presets)  # keep a record of which fixed values were changed
    meta_for = lambda keys: {k: clean_meta[k] for k in keys if k in clean_meta}
    payload = {
        "vendor": {**{k: v[k] for k in VENDOR_KEYS}, "aadhaar_last4": aadhaar_last4,
                   "preferred_bank_account_code": v["preferred_bank_account"],
                   "field_meta": meta_for(VENDOR_KEYS + ["preferred_bank_account"])},
        "bank": {**{col: v[k] for k, col in BANK_KEYS.items()}, "field_meta": meta_for(BANK_KEYS)},
        "pr": {**{col: v[k] for k, col in PR_KEYS.items()}, "field_meta": meta_for(PR_KEYS)},
    }
    return payload, {}
