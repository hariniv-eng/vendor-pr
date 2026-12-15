"""API tests: real OCR on generated made-up documents; the database replaced by a fake."""
import io
import json

import pytest
from fastapi.testclient import TestClient

from backend import main
from tests.test_rules import SETTINGS, good_form
from tools.make_samples import DOCS, make_image, make_invoice_pdf


class FakeRepo:
    def __init__(self):
        self.uploaded, self.removed, self.payload = {}, [], None
        self.fail = False

    def get_settings(self):
        return dict(SETTINGS)

    def upload(self, path, data, mime):
        self.uploaded[path] = mime

    def remove(self, paths):
        self.removed += paths

    def submit(self, payload):
        if self.fail:
            raise RuntimeError("db down")
        self.payload = payload
        return {"vendor_id": "v1", "bank_account_id": "b1", "pr_id": "p1"}


@pytest.fixture()
def client(monkeypatch):
    repo = FakeRepo()
    monkeypatch.setattr(main, "get_repo", lambda: repo)
    monkeypatch.setattr(main.app_settings, "get_repo", lambda: repo)
    with TestClient(main.app) as c:
        c.repo = repo
        yield c


def png(lines):
    buf = io.BytesIO()
    make_image(lines).save(buf, "PNG")
    return buf.getvalue()


def test_settings_fall_back_to_defaults_file(monkeypatch):
    from backend import settings as app_settings
    from backend.repo import NotConfigured
    def no_db():
        raise NotConfigured("x")
    monkeypatch.setattr(app_settings, "get_repo", no_db)
    with TestClient(main.app) as c:
        s = c.get("/api/settings").json()
    assert s["_source"] == "defaults"
    assert s["pr.program_code"] == "NIAT" and s["pr.sub_program_code"] == "NIAT 352"
    assert s["vendor.vendor_posting_group"] == "Non MSME" and s["pr.pay_to"] == "Default (Vendor)"


def test_ocr_fills_fields(client):
    r = client.post("/api/ocr/pan", files={"file": ("pan.png", png(DOCS["pan"]), "image/png")})
    assert r.status_code == 200
    assert r.json()["fields"]["pan"]["value"] == "ABCPT1234F"
    r = client.post("/api/ocr/passbook", files={"file": ("p.png", png(DOCS["passbook"]), "image/png")})
    assert r.json()["fields"]["ifsc_code"]["value"] == "SMPL0001234"


def test_ocr_invoice_pdf(client, tmp_path):
    p = tmp_path / "inv.pdf"
    make_invoice_pdf(p)
    r = client.post("/api/ocr/invoice", files={"file": ("inv.pdf", p.read_bytes(), "application/pdf")},
                    data={"vendor_pan": "ABCPT1234F"})
    f = r.json()["fields"]
    assert f["amount"]["value"] == "11800.00" and f["gst_rate"]["value"] == "18"


def test_ocr_unmasked_aadhaar_never_returns_full_number(client):
    r = client.post("/api/ocr/aadhaar",
                    files={"file": ("a.png", png(["Ravi Kumar Tester", "DOB: 01/01/1990", "2345 6789 0123"]), "image/png")})
    assert r.status_code == 200 and r.json()["extra"]["aadhaar_last4"] == "0123"
    assert "23456789" not in r.text.replace(" ", "")


def test_ocr_unmasked_aadhaar_rejected_in_strict_mode(client, monkeypatch):
    monkeypatch.setitem(SETTINGS, "aadhaar.require_masked", "true")
    r = client.post("/api/ocr/aadhaar",
                    files={"file": ("a.png", png(["Ravi Kumar Tester", "DOB: 01/01/1990", "2345 6789 0123"]), "image/png")})
    assert r.status_code == 422 and "masked" in r.json()["detail"]


def test_ocr_rejects_bad_files(client):
    r = client.post("/api/ocr/pan", files={"file": ("x.png", b"GIF89a...", "image/png")})
    assert r.status_code == 400


def _submit(client, values, last4="4321"):
    files = {k: (f"{k}.png", png(["test"]), "image/png") for k in ("pan_file", "passbook_file", "invoice_file")}
    data = {"data": json.dumps({"values": values, "field_meta": {}, "aadhaar_last4": last4})}
    return client.post("/api/submit", data=data, files=files)


def test_submit_success_uploads_three_files(client):
    r = _submit(client, good_form())
    assert r.status_code == 200 and r.json()["pr_id"] == "p1"
    assert len(client.repo.uploaded) == 3
    assert {d["doc_type"] for d in client.repo.payload["documents"]} == {"pan", "passbook", "invoice"}


def test_submit_validation_errors(client):
    r = _submit(client, good_form(phone_no="123"))
    assert r.status_code == 422 and "phone_no" in r.json()["errors"]
    assert client.repo.uploaded == {}


def test_submit_db_failure_cleans_up_files(client):
    client.repo.fail = True
    r = _submit(client, good_form())
    assert r.status_code == 500
    assert sorted(client.repo.removed) == sorted(client.repo.uploaded)


# ----------------------------------------------------------------- real-world layouts (made-up data)
from tools.make_samples import EAADHAAR_LETTER, PASSBOOK_SBI_STYLE, make_scanned_pdf  # noqa: E402


def test_sideways_pan_photo_is_rotated(client):
    buf = io.BytesIO()
    make_image(DOCS["pan"]).rotate(-90, expand=True).save(buf, "PNG")
    f = client.post("/api/ocr/pan", files={"file": ("pan.png", buf.getvalue(), "image/png")}).json()["fields"]
    assert f["pan"]["value"] == "ABCPT1234F"
    assert f["vendor_name"]["value"] == "RAVI KUMAR TESTER"


def test_eaadhaar_letter_fills_name_last4_and_address(client):
    d = client.post("/api/ocr/aadhaar", files={"file": ("a.png", png(EAADHAAR_LETTER), "image/png")}).json()
    assert d["extra"] == {"aadhaar_last4": "4321", "aadhaar_name": "RAVI KUMAR TESTER"}
    f = d["fields"]
    assert f["post_code"]["value"] == "500049"
    assert "C/O" not in f["address"]["value"] and "Plot-12" in f["address"]["value"]
    assert f["city"]["confidence"] < 0.85  # always needs a human check


def test_scanned_pdf_ignores_junk_text_layer(client, tmp_path):
    p = tmp_path / "pb.pdf"
    make_scanned_pdf(p, make_image(PASSBOOK_SBI_STYLE))
    f = client.post("/api/ocr/passbook", files={"file": ("pb.pdf", p.read_bytes(), "application/pdf")}).json()["fields"]
    assert f["ifsc_code"]["value"] == "SMPL0012345"
    assert f["bank_account_no"]["value"] == "30000000001"
    assert f["account_holder_name"]["value"] == "RAVI KUMAR TESTER"  # "Mr." stripped
    assert f["bank_branch_no"]["value"] == "12345"
    assert f["bank_address"]["value"] == "Samplenagar Branch, PLOT NO 7 & 8, TEST TOWERS, SAMPLE MAIN ROAD"
