"""Validators, parsers and submit rules. All data is made up."""
import pytest

from backend.ocr.engine import Row
from backend.ocr.parsers import (UnmaskedAadhaarError, names_match, parse_aadhaar,
                                 parse_date, parse_invoice, parse_pan, parse_passbook)
from backend.service import build_submission
from backend.validators import (gstin_check_char, is_email, is_gstin, is_ifsc, is_pan, is_phone, is_pin)

PAN = "ABCPT1234F"
GSTIN = "29" + PAN + "1Z" + gstin_check_char("29" + PAN + "1Z")
R = lambda *lines, score=0.98: [Row(t, score) for t in lines]


# ----------------------------------------------------------------- validators
def test_formats():
    assert is_pan(PAN) and not is_pan("ABCPT1234") and not is_pan("abcpt1234f")
    assert is_ifsc("SMPL0001234") and not is_ifsc("SMPL1001234")
    assert is_pin("560034") and not is_pin("060034") and not is_pin("56003")
    assert is_phone("9876543210") and is_phone("+91 98765 43210") and not is_phone("5876543210")
    assert is_email("ravi.tester@example.com") and not is_email("ravi@")
    assert is_gstin(GSTIN)
    bad = GSTIN[:14] + ("A" if GSTIN[14] != "A" else "B")
    assert not is_gstin(bad)


# ----------------------------------------------------------------- parsers
def test_pan_new_and_old_format():
    new = parse_pan(R("INCOME TAX DEPARTMENT", "Permanent Account Number", PAN, "Name", "RAVI KUMAR TESTER",
                      "Father's Name", "SURESH TESTER"))
    assert new["fields"]["pan"]["value"] == PAN
    assert new["fields"]["vendor_name"]["value"] == "RAVI KUMAR TESTER"
    old = parse_pan(R("INCOME TAX DEPARTMENT GOVT. OF INDIA", "RAVI KUMAR TESTER", "SURESH TESTER", "01/01/1990",
                      "Permanent Account Number", PAN))
    assert old["fields"]["vendor_name"]["value"] == "RAVI KUMAR TESTER"
    assert old["fields"]["vendor_name"]["confidence"] < 0.85  # fallback guess -> amber


def test_pan_ocr_confusion_fixed_with_lower_confidence():
    out = parse_pan(R(PAN, "ABCPTI234F"))  # exact token wins
    assert out["fields"]["pan"]["value"] == PAN
    fixed = parse_pan(R("Permanent Account Number", "ABCPTI234F"))  # I read instead of 1
    assert fixed["fields"]["pan"]["value"] == PAN and fixed["fields"]["pan"]["confidence"] < 0.85


def test_aadhaar_unmasked_is_masked_immediately_and_only_last4_kept():
    rows = R("Government of India", "Ravi Kumar Tester", "DOB: 01/01/1990", "2345 6789 0123")
    out = parse_aadhaar(rows)
    assert out["extra"] == {"aadhaar_unmasked": True, "aadhaar_last4": "0123", "aadhaar_name": "RAVI KUMAR TESTER"}
    assert "23456789" not in str(out).replace(" ", "")


def test_aadhaar_strict_mode_rejects_unmasked():
    with pytest.raises(UnmaskedAadhaarError):
        parse_aadhaar(R("Ravi Kumar Tester", "DOB: 01/01/1990", "234567890123"), require_masked=True)


def test_aadhaar_masked_card_front():
    out = parse_aadhaar(R("Government of India", "Ravi Kumar Tester", "DOB: 01/01/1990", "XXXX XXXX 4321"))
    assert out["extra"] == {"aadhaar_last4": "4321", "aadhaar_name": "RAVI KUMAR TESTER"}


def test_aadhaar_address_label_layout():
    out = parse_aadhaar(R("Address: 12-3 Sample Street, Test Layout,", "Koramangala, Bengaluru,",
                          "Karnataka - 560034", "XXXX XXXX 4321"))["fields"]
    assert out["post_code"]["value"] == "560034"
    assert out["city"]["value"] == "Bengaluru" and out["city"]["confidence"] < 0.85
    assert out["address"]["value"] == "12-3 Sample Street, Test Layout, Koramangala"


def test_aadhaar_single_front_page_unmasked_full_flow():
    """Front page of the e-Aadhaar letter with the full number showing (made-up data)."""
    rows = R("Government of India", "Enrolment No: 1111/22222/33333", "To,", "Ravi Kumar Tester",
             "C/O Suresh Kumar Tester", "Plot-12, Flat-3, Sample Residency", "Street-4, Test Colony",
             "Sampleville Mandal Testdistrict", "Telangana 500049", "9000000001", "Your Aadhaar No.",
             "2345 6789 0123", "Government of India", "Ravi Kumar Tester", "DOB: 01/01/1990", "Male",
             "2345 6789 0123")
    out = parse_aadhaar(rows)
    assert out["extra"]["aadhaar_last4"] == "0123" and out["extra"]["aadhaar_name"] == "RAVI KUMAR TESTER"
    f = out["fields"]
    assert f["post_code"]["value"] == "500049" and f["city"]["value"] == "Testdistrict"
    assert f["address"]["value"].startswith("Plot-12") and "C/O" not in f["address"]["value"]
    assert "23456789" not in str(out).replace(" ", "")


def test_passbook():
    out = parse_passbook(R("SAMPLE TEST BANK", "Branch Name: Koramangala", "IFSC: SMPLO001234",
                           "Name: RAVI KUMAR TESTER", "A/c No. 1234 5678 9012"))["fields"]
    assert out["ifsc_code"]["value"] == "SMPL0001234"  # O -> 0 fixed
    assert out["bank_account_no"]["value"] == "123456789012"
    assert out["account_holder_name"]["value"] == "RAVI KUMAR TESTER"


def test_passbook_bank_address_from_header_with_logo_overlap():
    """SBI-style header where the logo text is printed over 'PLOT' (made-up branch)."""
    rows = R("SBI Branch: TESTPUR Code: 99999", "STATE BANKOPLBT NO 5& 6, SAMPLE COMPLEX", "TESTNAGAR",
             "Email:branch@example.com", "Phone No.: 11111111", "IFSC: SBIN0099999 MICR: 500000000",
             "Name: Mr. Ravi Kumar Tester", "Account No.: 30000000001")
    f = parse_passbook(rows)["fields"]
    assert f["bank_address"]["value"] == "State Bank of India, Testpur Branch, PLOT NO 5 & 6, SAMPLE COMPLEX, TESTNAGAR"
    assert f["bank_address"]["confidence"] < 0.85  # cleaned up -> user confirms
    assert f["bank_branch_no"]["value"] == "99999"
    assert f["account_holder_name"]["value"] == "RAVI KUMAR TESTER"


def test_invoice_cgst_sgst_and_buyer_gstin_ignored():
    buyer = "29" + "AAACN0000A" + "1Z" + gstin_check_char("29AAACN0000A1Z")
    rows = R(f"Bill To GSTIN: {buyer}", f"GSTIN: {GSTIN}", "Inv No. T/42", "Date: 5 Nov 2026",
             "Sub Total 10,000.00", "CGST 9% 900.00", "SGST 9% 900.00", "Total 11,800.00")
    out = parse_invoice(rows, PAN, {buyer})["fields"]
    assert out["gst_number"]["value"] == GSTIN
    assert out["gst_rate"]["value"] == "18" and out["gst_amount"]["value"] == "1800.00"
    assert out["amount"]["value"] == "11800.00"
    assert out["invoice_number"]["value"] == "T/42" and out["invoice_date"]["value"] == "2026-11-05"


def test_invoice_without_gst():
    out = parse_invoice(R("Invoice Number: 17", "Invoice Date: 01-12-2026", "Amount Payable: Rs. 5,000"), PAN)["fields"]
    assert out["amount"]["value"] == "5000.00"
    assert not {"gst_number", "gst_rate", "gst_amount"} & out.keys()


def test_dates_and_names():
    assert parse_date("15/11/2026") == "2026-11-15"
    assert parse_date("Nov 31 2026") is None
    assert names_match("RAVI KUMAR TESTER", "Ravi Kumar Tester") == 1.0
    assert names_match("KUMAR RAVI TESTER", "Ravi Kumar Tester") == 1.0


# ----------------------------------------------------------------- submit rules
SETTINGS = {
    "vendor.responsible_department": "NIAT_tutors", "vendor.country_region_code": "IN",
    "vendor.gen_bus_posting_group": "Creditor", "vendor.vendor_posting_group": "Non MSME",
    "pr.responsible_department_general": "NIAT_tutors", "pr.program_code": "NIAT",
    "pr.sub_program_code": "NIAT 352", "pr.responsible_department_invoice": "NIAT_tutors",
    "pr.beneficiary_department": "NIAT_tutors", "pr.ship_to_location": "HBT",
    "pr.pay_to": "Default (Vendor)", "pr.included_in_budget": "Yes",
    "payment_terms.Invoice": "100% payment after service / goods delivered",
    "payment_terms.Quotation": "100% advance payment", "payment_terms.E-commerce": "",
    "gst_vendor_type.Individual": "Unregistered", "gst_vendor_type.Company": "Registered",
    "pr.expense_type": "OPEX", "pr.po_line_type": "G/L Account", "pr.po_location_code": "HBT",
    "pr.gst_group_code": "S18", "pr.gst_group_type": "Service",
    "ocr.confidence_threshold": "0.85",
}


def good_form(**over):
    f = {"requester_name": "Harini V", "requester_email": "harini@example.com",
         "vendor_name": "RAVI KUMAR TESTER", "pan": PAN, "address": "12-3 Sample Street", "city": "Bengaluru",
         "post_code": "560034", "phone_no": "+91 98765 43210", "email": "ravi.tester@example.com",
         "bank_account_no": "123456789012", "ifsc_code": "SMPL0001234", "account_holder_name": "RAVI KUMAR TESTER",
         "bank_address": "Sample Test Bank, Koramangala", "amount": "11,800.00", "invoice_number": "INV-1",
         "invoice_date": "2026-11-15", "purpose": "Tutoring - November", "program_code": "",
         "pr_type": "Invoice", "payment_terms": "100% payment after service / goods delivered",
         "start_date": "2026-11-01", "end_date": "2026-11-30", "service_delivered": "Completed and Reviewed",
         "invoice_received_date": "2026-11-20", "payment_nature": "One-time", "partner_type": "Individual",
         "service_delivered_remark": "Sessions taken", "po_description": "Tutoring sessions", "quantity": "2"}
    f.update(over)
    return f


def test_submit_ok_presets_from_settings_and_copies():
    payload, errors = build_submission(good_form(), {}, SETTINGS, "4321")
    assert errors == {}
    v, b, pr = payload["vendor"], payload["bank"], payload["pr"]
    assert v["partner_type"] == "Individual" and v["phone_no"] == "9876543210"
    assert pr["program_code"] == "NIAT"  # left blank -> default from settings
    assert pr["vendor_address"] == "12-3 Sample Street, Bengaluru, 560034"
    assert b["account_holder_email"] == "ravi.tester@example.com"
    assert v["aadhaar_last4"] == "4321" and "aadhaar" not in str(b)


def test_submit_keeps_edited_fixed_values_and_records_them():
    payload, errors = build_submission(good_form(ship_to_location="Brigatars", pay_to="Default (Vendor)"), {}, SETTINGS, "4321")
    assert errors == {}
    assert payload["pr"]["ship_to_location"] == "Brigatars"
    assert payload["pr"]["field_meta"]["ship_to_location"] == {"source": "preset-edited", "default": "HBT"}
    assert "pay_to" not in payload["pr"]["field_meta"]  # unchanged default
    assert payload["vendor"]["responsible_department"] == "NIAT_tutors"


def test_submit_every_automatic_field_is_editable():
    form = good_form(pr_vendor_name="RAVI K TESTER", pr_vendor_contact="9876543210",
                     vendor_no="V-000123", preferred_bank_account="SBI-MAIN", account_holder_email="ravi.bank@example.com")
    payload, errors = build_submission(form, {}, SETTINGS, "4321")
    assert errors == {}
    v, b, pr = payload["vendor"], payload["bank"], payload["pr"]
    assert v["vendor_no"] == "V-000123" and v["preferred_bank_account_code"] == "SBI-MAIN"
    assert pr["vendor_name"] == "RAVI K TESTER" and pr["vendor_contact"] == "9876543210"
    assert pr["vendor_address"] == "12-3 Sample Street, Bengaluru, 560034"  # left blank -> copied
    assert b["account_holder_email"] == "ravi.bank@example.com"


def test_submit_blank_automatic_fields_get_automatic_values():
    payload, _ = build_submission(good_form(), {}, SETTINGS, "4321")
    assert payload["vendor"]["preferred_bank_account_code"] == "123456789012"  # no bank Code -> account no.
    assert payload["vendor"]["vendor_no"] == ""
    _, errors = build_submission(good_form(partner_type="Partnership"), {}, SETTINGS, "4321")
    assert "Choose one of" in errors["partner_type"]


def test_submit_blocks_missing_invalid_and_partial_gst():
    _, errors = build_submission(good_form(email="", post_code="12345", gst_number=GSTIN, partner_type="Company"),
                                 {}, SETTINGS, "4321")
    assert errors["email"] == "Required"
    assert "PIN" in errors["post_code"]
    assert errors["gst_rate"] == errors["gst_amount"] == "Required for a Registered vendor"


def test_submit_blocks_unconfirmed_low_confidence_ocr():
    meta = {"city": {"source": "ocr:aadhaar_back", "confidence": 0.6, "confirmed": False}}
    _, errors = build_submission(good_form(), meta, SETTINGS, "4321")
    assert "confirm" in errors["city"]
    meta["city"]["confirmed"] = True
    _, errors = build_submission(good_form(), meta, SETTINGS, "4321")
    assert errors == {}


def test_submit_partner_type_must_be_chosen_and_aadhaar_needed():
    _, errors = build_submission(good_form(partner_type=""), {}, SETTINGS, None)
    assert errors["partner_type"] == "Required"
    assert "aadhaar" in errors


def test_submit_pr_details_po_line_and_tax_defaults():
    payload, errors = build_submission(good_form(), {}, SETTINGS, "4321")
    assert errors == {}
    pr = payload["pr"]
    # amount flows to Purchase Request Amount and Line Amount Excl. VAT
    assert pr["amount"] == pr["purchase_request_amount"] == pr["line_amount_excl_vat"] == "11800.00"
    assert pr["preferred_bank_account"] == payload["vendor"]["preferred_bank_account_code"] == "123456789012"
    assert (pr["expense_type"], pr["po_line_type"], pr["po_location_code"]) == ("OPEX", "G/L Account", "HBT")
    assert (pr["gst_group_code"], pr["gst_group_type"], pr["ship_to_location"]) == ("S18", "Service", "HBT")
    assert pr["gst_vendor_type"] == "Unregistered"  # no GST number on the invoice
    assert pr["gl_account_no"] == "" and pr["budget_line_no"] == ""
    assert pr["quantity"] == "2" and pr["pr_type"] == "Invoice"


def test_submit_gst_vendor_type_from_partner_type_and_is_editable():
    payload, errors = build_submission(good_form(partner_type="Company", gst_number=GSTIN, gst_rate="18",
                                                 gst_amount="1800"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["gst_vendor_type"] == "Registered"
    payload, errors = build_submission(good_form(partner_type=""), {}, SETTINGS, "4321")
    assert errors["partner_type"] == "Required"
    payload, errors = build_submission(good_form(gst_vendor_type="Registered", gst_number=GSTIN, gst_rate="18",
                                                 gst_amount="1800", purchase_request_amount="5000"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["gst_vendor_type"] == "Registered"
    payload, errors = build_submission(good_form(partner_type="Company", gst_vendor_type="Unregistered", gst_number=GSTIN, gst_rate="18",
                                                 gst_amount="1800", purchase_request_amount="5000"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["gst_vendor_type"] == "Unregistered"  # user may override
    assert payload["pr"]["field_meta"]["gst_vendor_type"] == {"source": "edited", "auto": "Registered"}
    assert payload["pr"]["purchase_request_amount"] == "5000"


def test_submit_new_pr_fields_are_checked():
    _, errors = build_submission(good_form(pr_type="", payment_terms="Monthly", quantity="0",
                                           start_date="2026-12-01", end_date="2026-11-01"), {}, SETTINGS, "4321")
    assert errors["pr_type"] == "Required"
    assert "Choose one of" in errors["payment_terms"]
    assert "quantity" in errors["quantity"]
    assert "on or after" in errors["end_date"]
    _, errors = build_submission(good_form(service_delivered_remark="", po_description=""), {}, SETTINGS, "4321")
    assert errors["service_delivered_remark"] == errors["po_description"] == "Required"


def test_submit_spec_v4_fields():
    payload, errors = build_submission(good_form(included_in_budget="Yes", budget_period="September"), {}, SETTINGS, "4321")
    assert errors == {}
    pr = payload["pr"]
    assert (pr["invoice_received_date"], pr["included_in_budget"], pr["budget_period"], pr["payment_nature"]) == \
        ("2026-11-20", "Yes", "September", "One-time")
    payload, errors = build_submission(good_form(included_in_budget="No"), {}, SETTINGS, "4321")  # editable
    assert errors == {} and payload["pr"]["included_in_budget"] == "No"
    _, errors = build_submission(good_form(payment_nature="", included_in_budget="Maybe", budget_period="Sept",
                                           service_delivered="Completed", invoice_received_date="2026-11-10"),
                                 {}, SETTINGS, "4321")
    assert errors["payment_nature"] == "Required"
    assert all("Choose one of" in errors[k] for k in ("included_in_budget", "budget_period", "service_delivered"))
    assert "before the invoice date" in errors["invoice_received_date"]


# ----------------------------------------------------------------- rules from the invoice (Dec 2026)
def test_invoice_fields_fill_received_date_budget_period_and_included():
    form = good_form(invoice_received_date="", budget_period="", included_in_budget="", invoice_date="2026-11-15")
    payload, errors = build_submission(form, {}, SETTINGS, "4321")
    assert errors == {}
    pr = payload["pr"]
    assert pr["invoice_received_date"] == "2026-11-15"   # = invoice date
    assert pr["budget_period"] == "November"             # month of the invoice date
    assert pr["included_in_budget"] == "Yes"             # fixed default
    payload, errors = build_submission(good_form(budget_period="December"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["budget_period"] == "December"  # user may change it
    assert payload["pr"]["field_meta"]["budget_period"] == {"source": "edited", "auto": "November"}


def test_registered_vendor_needs_gst_number_unregistered_does_not():
    # Individual -> Unregistered: no GST fields needed, even a partly filled one
    payload, errors = build_submission(good_form(partner_type="Individual", gst_rate="18"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["gst_vendor_type"] == "Unregistered" and payload["pr"]["gst_number"] == ""
    # Company -> Registered: GST number, rate and amount all required
    _, errors = build_submission(good_form(partner_type="Company"), {}, SETTINGS, "4321")
    assert all(errors[k] == "Required for a Registered vendor" for k in ("gst_number", "gst_rate", "gst_amount"))
    # a Company marked Unregistered by the user needs no GST
    payload, errors = build_submission(good_form(partner_type="Company", gst_vendor_type="Unregistered"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["field_meta"]["gst_vendor_type"] == {"source": "edited", "auto": "Registered"}
    _, errors = build_submission(good_form(gst_vendor_type="Registered"), {}, SETTINGS, "4321")
    assert errors["gst_number"] == "Required for a Registered vendor"


def test_invoice_partner_type_company_or_individual():
    company = R("SAMPLE LEARNING SOLUTIONS PVT LTD", "12 Test Road, Bengaluru", "Bill To: NxtWave Disruptive Technologies",
                "Invoice No: 9", "Description  Amount", "Tutoring services 5,000")
    out = parse_invoice(company, None, set(), {"NxtWave"})["fields"]["partner_type"]
    assert out["value"] == "Company" and out["confidence"] >= 0.85
    person = R("Ravi Kumar Tester", "12 Test Road, Bengaluru", "Bill To: NxtWave Disruptive Technologies Pvt Ltd",
               "Invoice No: 9", "Description  Amount", "Tutoring services 5,000")
    out = parse_invoice(person, None, set(), {"NxtWave"})["fields"]["partner_type"]
    assert out["value"] == "Individual" and out["confidence"] < 0.85  # amber: user confirms
    # our own company name in the header is never taken as the vendor's
    ours = R("Invoice to NxtWave Pvt Ltd", "Ravi Kumar Tester", "Amount 5,000")
    assert parse_invoice(R("NxtWave Pvt Ltd", "Ravi Kumar Tester"), None, set(), {"NxtWave"})["fields"]["partner_type"]["value"] == "Individual"
    assert parse_invoice(ours, None, set(), {"NxtWave"})["fields"]["partner_type"]["value"] == "Individual"


def test_document_type_sets_pr_type():
    kind = lambda *lines: parse_invoice(R(*lines), None)["fields"].get("pr_type", {}).get("value")
    assert kind("TAX INVOICE", "Ravi Kumar Tester", "Invoice No: 9", "Total 5,000") == "Invoice"
    assert kind("QUOTATION", "Sample Solutions Pvt Ltd", "Quotation No: Q-7", "Total 5,000") == "Quotation"
    assert kind("PROFORMA INVOICE", "Sample Solutions Pvt Ltd", "Total 5,000") == "Quotation"
    assert kind("Tax Invoice", "Sold By: Sample Retail Pvt Ltd", "Order Number: 403-111", "Total 999") == "E-commerce"
    # "as per quotation" lower down does not make an invoice a quotation
    assert kind("TAX INVOICE", "Ravi", "a", "b", "c", "d", "e", "f", "Supplied as per your quotation Q-7") == "Invoice"
    assert parse_invoice(R("QUOTATION", "Quotation No: Q-7"), None)["fields"]["invoice_number"]["value"] == "Q-7"


def test_payment_terms_follow_pr_type():
    for pr_type, terms in (("Invoice", "100% payment after service / goods delivered"),
                           ("Quotation", "100% advance payment")):
        payload, errors = build_submission(good_form(pr_type=pr_type, payment_terms=""), {}, SETTINGS, "4321")
        assert errors == {} and payload["pr"]["payment_terms"] == terms
    _, errors = build_submission(good_form(pr_type="E-commerce", payment_terms=""), {}, SETTINGS, "4321")
    assert errors["payment_terms"] == "Required"  # no rule yet: chosen on the form
    payload, errors = build_submission(good_form(pr_type="Quotation", payment_terms="Others"), {}, SETTINGS, "4321")
    assert errors == {} and payload["pr"]["payment_terms"] == "Others"  # editable
