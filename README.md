# Vendor Purchase Requisition (PR) app

Upload a vendor's PAN, Aadhaar (front page only — it has name, DOB and address), bank passbook
front page and invoice. The form fills itself using **offline OCR** (RapidOCR — runs on this
machine, no external API). Sideways/upside-down photos and scanned PDFs are handled.

- **Frontend:** HTML + Tailwind CSS (+ a small vanilla JS file for upload/autofill) — `frontend/`
- **Backend:** Python + FastAPI — `backend/`
- **Database:** PostgreSQL — Replit's built-in database (`DATABASE_URL`) — `database/schema.sql`
- **File storage:** Replit App Storage on Replit; the folder `data/uploads/` when run on a PC

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env        # then fill in DATABASE_URL
.venv\Scripts\python tools\download_models.py   # one-time download of the accurate OCR models (~140 MB)
```

After that one download everything runs offline. On a machine without internet the app falls back
to the smaller bundled models (set `OCR_QUALITY=fast` in `.env` to force that).

**Database.** On Replit, add a PostgreSQL database (Tools → **Database**); Replit sets `DATABASE_URL`
for you. On a PC, put a `DATABASE_URL` in `.env` (you can use the one from Replit's Secrets). The app
creates the tables by itself on first start from `database/schema.sql` (the `settings` table with every
preset value, and the `submit_pr` function that saves vendor + bank + PR in one transaction). Without a
database the form and OCR still work; only Submit is unavailable.

**Uploaded files.** On Replit, create a bucket once in Tools → **App Storage**. On a PC the files go to
`data/uploads/` (not committed to git).

## Run

```powershell
.venv\Scripts\python -m uvicorn backend.main:app --reload
```

Open http://127.0.0.1:8000. Want test documents? `python tools/make_samples.py` writes made-up
ones to `samples/`.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

## How it behaves

| Rule | Where |
|---|---|
| Presets come from the `settings` table (edit rows there, no code change) | `database/schema.sql`, `backend/service.py` |
| Red box on missing/invalid required fields; Submit blocked | `frontend/js/app.js`, re-checked in `backend/service.py` |
| Amber box on OCR values below `ocr.confidence_threshold` until confirmed or edited | same |
| PAN, IFSC, PIN, email, phone, GSTIN (with check digit) validation | `backend/validators.py`, `frontend/js/validators.js` |
| Partner Type from the invoice: a company name in the seller's part (above "Bill To") → Company, otherwise Individual (amber, confirm). Our own names in `invoice.company_names` are skipped | `backend/ocr/parsers.py` |
| GST Vendor Type from Partner Type: Company → Registered, Individual → Unregistered (`gst_vendor_type.*` settings). Registered → GST number, rate and amount required; Unregistered → none of them needed | `backend/service.py`, `frontend/js/app.js` |
| PR Type from the uploaded document: online-store order → E-commerce, "Quotation / Proforma / Estimate" heading → Quotation, "Invoice / Bill" → Invoice. Payment Terms follow it (`payment_terms.<PR Type>` settings): Invoice → after delivery, Quotation → advance | `backend/ocr/parsers.py`, `backend/service.py` |
| Vendor Invoice Received Date = invoice date; Budget Period = month of the invoice date; Included in Budget = `Yes` (`pr.included_in_budget`). All editable | |
| Name from PAN, compared with the Aadhaar name (mismatch → amber) | |
| Aadhaar: a full 12-digit number is masked the moment it is read; only the last 4 digits are kept; Aadhaar files are never stored. Set `aadhaar.require_masked` = `true` to reject unmasked copies instead | `backend/ocr/parsers.py` |
| Bank address: read from the passbook header (bank name from IFSC prefix + branch + branch address) | `backend/ocr/parsers.py` |

## Bank address

Read from the passbook header. Optional fallback: a CSV at `data/IFSC.csv` with
`IFSC, BANK, BRANCH, ADDRESS` columns fills it when the passbook has no readable address.

## Open points

- Bank "Code" field — meaning to be confirmed (free text, optional for now).
- Shipping Location Code is now `HBT` (spec v3); re-running `schema.sql` replaces the old "Brigade Towers" default only.
- Line Amount Excl. VAT copies Amount, as the spec says. The invoice OCR reads the grand total, so when GST is
  charged, check whether this should be the amount before GST.
- Budget Line No., Included in Budget, Budget Period and the G/L account No. are optional until their source is decided.
- Service / Goods Delivered has one option so far ("Completed and Reviewed"); add others in `backend/fields.py` when known.
- The fifth mandatory Invoice Details dimension is not yet named in the spec.
- Add our own GSTINs to `invoice.company_gstins` so they're never picked as the vendor's GSTIN.
