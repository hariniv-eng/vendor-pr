"""Generate MADE-UP sample documents for trying the app and for tests.
All names, numbers and addresses below are fictional test data.

    python tools/make_samples.py            -> writes samples/*.png and samples/invoice.pdf
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backend.validators import gstin_check_char  # noqa: E402

TEST_PAN = "ABCPT1234F"
TEST_GSTIN = "29" + TEST_PAN + "1Z" + gstin_check_char("29" + TEST_PAN + "1Z")
TEST_NAME = "RAVI KUMAR TESTER"

DOCS = {
    "pan": ["INCOME TAX DEPARTMENT", "GOVT. OF INDIA", "Permanent Account Number Card", TEST_PAN,
            "Name", TEST_NAME, "Father's Name", "SURESH KUMAR TESTER", "Date of Birth", "01/01/1990"],
    "passbook": ["SAMPLE TEST BANK", "Branch: Koramangala", "Branch Code: 001234",
                 "IFSC Code: SMPL0001234", "Account Holder Name: RAVI KUMAR TESTER",
                 "Account No: 123456789012", "Customer ID: 998877"],
}

# Real-world layouts (all data still made up)
EAADHAAR_LETTER = ["Unique Identification Authority of India", "Government of India",
                   "Enrollment No.: 1111/22222/33333", "To,", "Ravi Kumar Tester", "C/O Suresh Kumar Tester",
                   "Plot-12, Flat-3, Sample Residency", "Street-4, Test Colony", "Sampleville Mandal Testdistrict",
                   "Telangana 500049", "9000000001", "Your Aadhaar No.", "XXXX XXXX 4321",
                   "Government of India", "Ravi Kumar Tester", "DOB: 01/01/1990", "Male", "XXXX XXXX 4321"]
PASSBOOK_SBI_STYLE = ["SAMPLE TEST BANK   Branch: SAMPLENAGAR   Code: 12345", "PLOT NO 7 & 8, TEST TOWERS",
                      "SAMPLE MAIN ROAD", "Email: branch.12345@example.com", "IFSC: SMPL0012345   MICR: 500000000",
                      "Name: Mr. Ravi Kumar Tester", "CIF Number : 99999999999", "Account No.: 30000000001",
                      "A/c Type : REGULAR SAVINGS BANK ACCOUNT"]

INVOICE = ["TAX INVOICE", "Ravi Kumar Tester", f"GSTIN: {TEST_GSTIN}",
           "Invoice No: INV-2026-0042", "Invoice Date: 15/11/2026",
           "Description: Tutoring sessions - November 2026", "Taxable Value: 10,000.00",
           "IGST @ 18% 1,800.00", "Grand Total: 11,800.00"]


def _font(size=34):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def make_image(lines: list[str]) -> Image.Image:
    f = _font()
    img = Image.new("RGB", (1300, 90 + 70 * len(lines)), "white")
    d = ImageDraw.Draw(img)
    for i, t in enumerate(lines):
        d.text((50, 45 + i * 70), t, fill="black", font=f)
    return img


def make_invoice_pdf(path: Path, lines=INVOICE) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    for i, t in enumerate(lines):
        page.insert_text((60, 80 + i * 28), t, fontsize=13)
    doc.save(path)
    doc.close()


def make_scanned_pdf(path: Path, img: Image.Image, junk: str = "OHARAVATH SBil00::!IJ00 ~~ 1\\0 ;mt/") -> None:
    """A 'scanned' PDF: page is an image, plus the kind of junk text layer scanners add."""
    import io
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=img.width * 0.5, height=img.height * 0.5)
    page.insert_image(page.rect, stream=buf.getvalue())
    for i in range(4):
        page.insert_text((20, 40 + i * 30), junk, fontsize=10, render_mode=3)  # invisible text
    doc.save(path)
    doc.close()


def main():
    out = ROOT / "samples"
    out.mkdir(exist_ok=True)
    for name, lines in DOCS.items():
        make_image(lines).save(out / f"{name}.png")
    make_invoice_pdf(out / "invoice.pdf")
    make_image(INVOICE).save(out / "invoice.png")
    make_image(DOCS["pan"]).rotate(-90, expand=True).save(out / "pan_sideways.png")
    make_image(EAADHAAR_LETTER).save(out / "aadhaar.png")
    make_scanned_pdf(out / "passbook_scanned.pdf", make_image(PASSBOOK_SBI_STYLE))
    print(f"Wrote made-up samples to {out}")


if __name__ == "__main__":
    main()
