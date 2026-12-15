"""Turn OCR rows into form fields, one parser per document type.

Each parser returns {"fields": {key: {"value", "confidence", "note"?}}, "extra": {...}}.
Confidence = OCR score of the source line, reduced when the value was found by a
heuristic (e.g. guessing the city) so that it shows amber for the user to confirm.
"""
from __future__ import annotations

import difflib
import re
from datetime import date

from backend.ocr.engine import Row
from backend.validators import GSTIN_RE, IFSC_RE, PAN_RE, gstin_check_char, is_gstin


class UnmaskedAadhaarError(ValueError):
    pass


# --------------------------------------------------------------------------- helpers
def _field(value, confidence, note=None):
    out = {"value": value, "confidence": round(float(confidence), 3)}
    if note:
        out["note"] = note
    return out


_NAME_STOP = {
    "INCOME", "TAX", "DEPARTMENT", "GOVT", "GOVERNMENT", "INDIA", "PERMANENT", "ACCOUNT",
    "NUMBER", "CARD", "SIGNATURE", "FATHER", "FATHERS", "DATE", "BIRTH", "DOB", "MALE",
    "FEMALE", "ADDRESS", "BANK", "BRANCH", "IFSC", "PASSBOOK", "SAVINGS", "CUSTOMER",
    "NAME", "OF", "UNIQUE", "IDENTIFICATION", "AUTHORITY", "AADHAAR", "YEAR", "LIMITED", "LTD",
}


def is_name_like(text: str) -> bool:
    t = text.strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z .']{1,60}", t):
        return False
    words = re.findall(r"[A-Za-z]+", t.upper())
    return bool(words) and not any(w in _NAME_STOP for w in words) and any(len(w) >= 2 for w in words)


_HONORIFIC = re.compile(r"^(MR|MRS|MS|MISS|SHRI|SRI|SMT|KUM|KUMARI|DR|M/S)\.?\s+", re.I)


def clean_name(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip(" .:")
    t = _HONORIFIC.sub("", t)
    return t.strip(" .").upper()


def names_match(a: str, b: str) -> float:
    """0..1 similarity, order-insensitive (handles 'KUMAR RAVI' vs 'Ravi Kumar')."""
    ta = " ".join(sorted(re.findall(r"[A-Z]+", (a or "").upper())))
    tb = " ".join(sorted(re.findall(r"[A-Z]+", (b or "").upper())))
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb).ratio()


def find_label(rows: list[Row], label_re: str, value_re: str | None = None, lookahead: int = 2,
               skip_re: str | None = None, last: bool = False):
    """Find a value written after a label, on the same line or the next lines.
    Returns (value_text, score) or (None, 0)."""
    lab = re.compile(label_re, re.I)
    val = re.compile(value_re, re.I) if value_re else None
    skip = re.compile(skip_re, re.I) if skip_re else None
    order = range(len(rows) - 1, -1, -1) if last else range(len(rows))
    for i in order:
        row = rows[i]
        if skip and skip.search(row.text):
            continue
        m = lab.search(row.text)
        if not m:
            continue
        candidates = [(row.text[m.end():].strip(" :-.#|"), row.score)]
        candidates += [(r.text.strip(), r.score) for r in rows[i + 1:i + 1 + lookahead]]
        for text, score in candidates:
            if not text:
                continue
            if val is None:
                return text, score
            vm = val.search(text)
            if vm:
                return vm.group(1) if vm.groups() else vm.group(0), score
    return None, 0.0


# --------------------------------------------------------------------------- Aadhaar privacy
_UNMASKED_AADHAAR = re.compile(r"(?<![\dX*])\d{4}[ \-]?\d{4}[ \-]?\d{4}(?![ \-]?\d)")
_MASKED_AADHAAR = re.compile(r"[X*•×]{4}[ \-]?[X*•×]{4}[ \-]?(\d{4})", re.I)


def mask_aadhaar(rows: list[Row], require_masked: bool = False) -> tuple[list[Row], bool]:
    """Replace any full 12-digit Aadhaar number with XXXX XXXX dddd straight after OCR,
    so nothing downstream (parsers, response, logs, database) ever sees it.
    Returns (masked_rows, full_number_was_present)."""
    found = any(_UNMASKED_AADHAAR.search(r.text) for r in rows)
    if found and require_masked:
        raise UnmaskedAadhaarError(
            "This Aadhaar shows the full 12-digit number. Please upload a masked Aadhaar "
            "(only the last 4 digits visible). Nothing from this file was saved.")
    hide = lambda m: "XXXX XXXX " + re.sub(r"\D", "", m.group())[-4:]
    return [Row(_UNMASKED_AADHAAR.sub(hide, r.text), r.score) for r in rows], found


# --------------------------------------------------------------------------- PAN
_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G"}
_TO_DIGIT = {"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "B": "8", "G": "6"}
_PAN_HOLDER_TYPES = set("ABCFGHJLPT")


def _fix_pan(tok: str) -> str:
    chars = list(tok)
    for i in list(range(5)) + [9]:
        chars[i] = _TO_LETTER.get(chars[i], chars[i])
    for i in range(5, 9):
        chars[i] = _TO_DIGIT.get(chars[i], chars[i])
    return "".join(chars)


def find_pan(rows: list[Row]):
    ok = lambda c: PAN_RE.match(c) and c[3] in _PAN_HOLDER_TYPES
    # 1) exact standalone token
    for r in rows:
        for tok in re.findall(r"(?<![A-Z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Z0-9])", r.text.upper()):
            if ok(tok):
                return tok, r.score
    # 2) 10-char token after fixing common OCR confusions (O/0, I/1, S/5, B/8 …)
    for r in rows:
        for tok in re.split(r"[^A-Z0-9]", r.text.upper()):
            if len(tok) == 10 and ok(_fix_pan(tok)):
                return _fix_pan(tok), r.score * 0.8
    # 3) PAN split by stray spaces, e.g. "ABCPK 1234 F"
    for r in rows:
        for tok in re.findall(r"[A-Z]{5}[0-9]{4}[A-Z]", r.text.upper().replace(" ", "")):
            if ok(tok):
                return tok, r.score * 0.9
    return None, 0.0


def parse_pan(rows: list[Row]) -> dict:
    fields = {}
    pan, sc = find_pan(rows)
    if pan:
        fields["pan"] = _field(pan, sc)

    name, nsc = None, 0.0
    for i, r in enumerate(rows):  # new-format card: "Name" label, value on next line
        if re.search(r"\bname\b", r.text, re.I) and not re.search(r"father|पिता", r.text, re.I):
            rest = re.split(r"\bname\b", r.text, flags=re.I)[-1].strip(" :/")
            for text, score in [(rest, r.score)] + [(x.text, x.score) for x in rows[i + 1:i + 3]]:
                if text and is_name_like(text):
                    name, nsc = clean_name(text), score
                    break
            if name:
                break
    if not name:  # old-format card: first name-like line after the header
        start = next((i for i, r in enumerate(rows) if re.search(r"INCOME\s*TAX|GOVT", r.text, re.I)), -1)
        for r in rows[start + 1:]:
            if is_name_like(r.text):
                name, nsc = clean_name(r.text), r.score * 0.7
                break
    if name:
        fields["vendor_name"] = _field(name, nsc)
    return {"fields": fields, "extra": {}}


# --------------------------------------------------------------------------- Aadhaar
_STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat",
    "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh",
    "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Orissa", "Punjab",
    "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand",
    "West Bengal", "Delhi", "Jammu and Kashmir", "Ladakh", "Puducherry", "Chandigarh",
    "Andaman and Nicobar", "Dadra and Nagar Haveli", "Daman and Diu", "Lakshadweep",
]
_PIN_IN_TEXT = re.compile(r"(?<!\d)([1-9]\d{2}\s?\d{3})(?!\d)")
_STOP_ROW = re.compile(r"[X*•×]{4}|VID|help@|www\.|uidai|1947|Aadhaar", re.I)


def pack_address(parts: list[str], max1: int = 100, max2: int = 50) -> tuple[str, str]:
    a1, a2 = "", ""
    for p in parts:
        if not a2 and len(a1) + len(p) + (2 if a1 else 0) <= max1:
            a1 = f"{a1}, {p}" if a1 else p
        else:
            a2 = f"{a2}, {p}" if a2 else p
    return a1, a2[:max2]


_RELATION = re.compile(r"^\s*(C|S|D|W)\s*/\s*O\b", re.I)


def _aadhaar_address_lines(rows: list[Row]):
    """Address lines from either layout. Returns [(text, score)] or []."""
    # Aadhaar card back: "Address: ..." label
    start = next((i for i, r in enumerate(rows) if re.search(r"\bAddress\b", r.text, re.I)), None)
    if start is not None:
        first = re.split(r"\bAddress\b\s*[:\-]?", rows[start].text, flags=re.I)[-1].strip()
        lines = [(first, rows[start].score)] if first else []
        following = rows[start + 1:start + 8]
    else:
        # e-Aadhaar letter: "To," then the name, then the address lines
        to_i = next((i for i, r in enumerate(rows) if re.fullmatch(r"\s*To\s*[,.]?\s*", r.text, re.I)), None)
        if to_i is None:
            return []
        rest = rows[to_i + 1:to_i + 12]
        name_i = next((i for i, r in enumerate(rest) if is_name_like(r.text)), None)
        if name_i is None:
            return []
        lines, following = [], rest[name_i + 1:]
    for r in following:
        if _STOP_ROW.search(r.text) or re.fullmatch(r"[\d\s+\-]{8,}", r.text.strip()):
            break  # masked number / footer / phone number line
        lines.append((r.text.strip(), r.score))
        if _PIN_IN_TEXT.search(r.text):
            break
    return lines


def _parse_address(lines) -> dict:
    fields = {}
    full = ", ".join(t for t, _ in lines)
    score = min(s for _, s in lines)
    pins = _PIN_IN_TEXT.findall(full)
    if pins:
        fields["post_code"] = _field(pins[-1].replace(" ", ""), score)
        full = full[:full.rfind(pins[-1])]
    full = re.sub(r"\s+", " ", full)
    parts = [p.strip(" -.:") for p in full.split(",") if p.strip(" -.:")]
    parts = [p for p in parts if not _RELATION.match(p)]  # drop "C/O <person>" — not part of the location

    state_i = None
    for i in range(len(parts) - 1, -1, -1):
        if any(st.lower() in parts[i].lower() for st in _STATES):
            state_i = i
            break
    city_i = (state_i - 1) if state_i else (len(parts) - 1)
    addr_parts = parts
    if 0 <= city_i < len(parts):
        city_part = re.sub(r"^(dist(rict)?|city|vtc|po|sub\s*district)\s*[:.\-]?\s*", "", parts[city_i], flags=re.I)
        words = city_part.split()
        if len(words) > 2:  # e.g. "Miyapur Serilingampally K.v. Rangareddy": district is last
            city, leftover = words[-1], " ".join(words[:-1])
            addr_parts = parts[:city_i] + [leftover]
        else:
            city, addr_parts = city_part, parts[:city_i]
        fields["city"] = _field(city.strip(" .").title(), min(score, 0.6), "City is a best guess from the address — please check")
    a1, a2 = pack_address(addr_parts or parts)
    if a1:
        fields["address"] = _field(a1, min(score, 0.8), "Address assembled from several lines — please check")
    if a2:
        fields["address_2"] = _field(a2, min(score, 0.8))
    return fields


def parse_aadhaar(rows: list[Row], require_masked: bool = False) -> dict:
    """One Aadhaar page (card front or e-Aadhaar letter) carries name, DOB, number and address.
    Returns the name and last 4 digits (extra) and the address (fields)."""
    rows, was_unmasked = mask_aadhaar(rows, require_masked)
    extra = {"aadhaar_unmasked": True} if was_unmasked else {}
    for r in rows:
        m = _MASKED_AADHAAR.search(r.text)
        if m:
            extra["aadhaar_last4"] = m.group(1)
            break
    dob_i = next((i for i, r in enumerate(rows)
                  if re.search(r"DOB|D\.O\.B|Date of Birth|Year of Birth|YOB|जन्म", r.text, re.I)), None)
    if dob_i is not None:
        for r in rows[:dob_i][::-1]:
            if is_name_like(r.text):
                extra["aadhaar_name"] = clean_name(r.text)
                break
    lines = _aadhaar_address_lines(rows)
    fields = _parse_address(lines) if lines else {}
    return {"fields": fields, "extra": extra}


# --------------------------------------------------------------------------- passbook
def find_ifsc(rows: list[Row]):
    def fix(tok):
        t = list(tok)
        if t[4] in "OoD":
            t[4] = "0"
        return "".join(t)
    ordered = sorted(rows, key=lambda r: 0 if re.search(r"IFS", r.text, re.I) else 1)
    for r in ordered:
        for tok in re.findall(r"[A-Z0-9]{11}", r.text.upper().replace(" ", "")):
            for cand, f in ((tok, 1.0), (fix(tok), 0.8)):
                if IFSC_RE.match(cand) and cand[:4].isalpha():
                    return cand, r.score * f
    return None, 0.0


def parse_passbook(rows: list[Row]) -> dict:
    fields = {}
    ifsc, sc = find_ifsc(rows)
    if ifsc:
        fields["ifsc_code"] = _field(ifsc, sc)

    acc, asc = find_label(rows, r"\b(a/?c|acc(ou)?n?t|account)\.?\s*(no|number|num)\b\.?",
                          r"(\d[\d ]{7,20}\d)")
    if acc:
        acc = acc.replace(" ", "")
    if not acc or not (9 <= len(acc) <= 18):
        acc = None
        for r in rows:  # fallback: any standalone 9–18 digit number
            m = re.search(r"(?<!\d)(\d{9,18})(?!\d)", r.text.replace(" ", ""))
            if m and not re.search(r"phone|mobile|cif|customer\s*id|micr", r.text, re.I):
                acc, asc = m.group(1), r.score * 0.5
                break
    if acc:
        fields["bank_account_no"] = _field(acc, asc)

    name, nsc = find_label(rows, r"\b(a/?c\s*holder(\s*name)?|account\s*holder(\s*name)?|customer\s*name|name)\b",
                           r"([A-Za-z][A-Za-z .']{1,60})",
                           skip_re=r"branch\s*name|bank\s*name|nominee|father|mother|spouse")
    if name and is_name_like(name):
        fields["account_holder_name"] = _field(clean_name(name), nsc)

    br, bsc = find_label(rows, r"\bbranch\s*(code|no|number)\b\.?", r"\b([A-Z0-9]{3,8})\b")
    if not br:  # SBI style: "Branch: MIYAPUR   Code: 21300" on one line
        for r in rows:
            m = re.search(r"\bbranch\b.*?\bcode\s*[:.]?\s*([A-Z0-9]{3,8})\b", r.text, re.I)
            if m:
                br, bsc = m.group(1), r.score
                break
    if br:
        fields["bank_branch_no"] = _field(br.upper(), bsc)

    addr = bank_address_from_passbook(rows, ifsc)
    if addr:
        fields["bank_address"] = addr
    return {"fields": fields, "extra": {}}


# Offline IFSC prefix -> bank name (first 4 letters of the IFSC). No lookup service.
BANK_NAMES = {
    "SBIN": "State Bank of India", "HDFC": "HDFC Bank", "ICIC": "ICICI Bank", "UTIB": "Axis Bank",
    "KKBK": "Kotak Mahindra Bank", "PUNB": "Punjab National Bank", "BARB": "Bank of Baroda",
    "CNRB": "Canara Bank", "UBIN": "Union Bank of India", "IDIB": "Indian Bank", "IOBA": "Indian Overseas Bank",
    "BKID": "Bank of India", "MAHB": "Bank of Maharashtra", "CBIN": "Central Bank of India",
    "UCBA": "UCO Bank", "PSIB": "Punjab & Sind Bank", "YESB": "Yes Bank", "INDB": "IndusInd Bank",
    "IDFB": "IDFC FIRST Bank", "FDRL": "Federal Bank", "KARB": "Karnataka Bank", "KVBL": "Karur Vysya Bank",
    "SIBL": "South Indian Bank", "TMBL": "Tamilnad Mercantile Bank", "CIUB": "City Union Bank",
    "AUBL": "AU Small Finance Bank", "ESFB": "Equitas Small Finance Bank", "UJVN": "Ujjivan Small Finance Bank",
    "RATN": "RBL Bank", "DCBL": "DCB Bank", "DBSS": "DBS Bank India", "JAKA": "Jammu & Kashmir Bank",
    "BDBL": "Bandhan Bank", "IBKL": "IDBI Bank", "APGB": "Andhra Pradesh Grameena Vikas Bank",
    "APGV": "Andhra Pragathi Grameena Bank", "TGMB": "Telangana Grameena Bank", "KSCB": "Karnataka State Co-op Apex Bank",
    "PYTM": "Paytm Payments Bank", "AIRP": "Airtel Payments Bank", "IPOS": "India Post Payments Bank",
    "FINO": "Fino Payments Bank", "CSBK": "CSB Bank", "NTBL": "Nainital Bank", "SCBL": "Standard Chartered Bank",
    "HSBC": "HSBC", "CITI": "Citibank",
}

_HEADER_STOP = re.compile(r"e-?mail|phone|tel\b|fax|ifs|micr|\bname\b|a/?c\b|account|cif|customer|"
                          r"nominee|mop|buss|hrs|timing|date", re.I)
_BRANCH_RE = re.compile(r"\bbranch\s*(?:name)?\s*[:\-]\s*([A-Za-z][A-Za-z .&()'-]{1,40}?)"
                        r"(?=\s+(?:code|ifsc|br\.?\s*code)\b|\s{2,}|$)", re.I)


def _clean_header_line(text: str) -> str:
    t = re.sub(r"\b(code|br\.?\s*code)\s*[:.]?\s*\w+", " ", text, flags=re.I)  # branch code lives in its own field
    # bank logo text printed over the address (e.g. "STATE BANK OF INDIA" over "PLOT")
    t = re.sub(r"^\W*(?:S\s*B\s*I\b|STATE\s*BANK(?:\s*OF)?(?:\s*INDIA)?)\s*", "", t, flags=re.I)
    t = re.sub(r"^[O0]?\s*P\s*L\s*[O0B]?\s*[TFf]\b", "PLOT", t)  # "OPLBT"/"PLOf" -> "PLOT"
    t = re.sub(r"(\d)\s*&\s*(\d)", r"\1 & \2", t)
    return re.sub(r"\s+", " ", t).strip(" ,.:;-")


def bank_address_from_passbook(rows: list[Row], ifsc: str | None):
    """Bank + branch + branch address from the passbook header (the lines under 'Branch:'
    and above Email / Phone / IFSC)."""
    br_i = next((i for i, r in enumerate(rows) if re.search(r"\bbranch\b", r.text, re.I)
                 and not re.search(r"manager|code\s*[:.]?\s*$", r.text, re.I)), None)
    parts, scores, cleaned = [], [], False
    bank = BANK_NAMES.get((ifsc or "")[:4])
    if bank:
        parts.append(bank)
    if br_i is None:
        return None
    m = _BRANCH_RE.search(rows[br_i].text)
    if m:
        parts.append(f"{m.group(1).strip().title()} Branch")
        scores.append(rows[br_i].score)
    # an explicit "Branch Address:" label on the same line
    lab = re.search(r"branch\s*address\s*[:\-]\s*(.+)", rows[br_i].text, re.I)
    if lab:
        parts.append(_clean_header_line(lab.group(1)))
    for r in rows[br_i + 1:br_i + 5]:
        if _HEADER_STOP.search(r.text):
            break
        line = _clean_header_line(r.text)
        cleaned |= line.upper() != re.sub(r"\s+", " ", r.text).strip(" ,.:;-").upper()
        if len(line) >= 3 and re.search(r"[A-Za-z]{3}", line):
            parts.append(line)
            scores.append(r.score)
    if len(parts) <= (1 if bank else 0) + (1 if m else 0):
        return None  # no address lines found
    score = min(scores) if scores else 0.5
    if cleaned or score < 0.9:
        return _field(", ".join(parts), min(score, 0.8), "Read from the passbook header — please check")
    return _field(", ".join(parts), score)


# --------------------------------------------------------------------------- invoice
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_NUM = re.compile(r"(?<!\d)(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4}|\d{2})(?!\d)")
_DATE_TXT = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s\-]*([A-Za-z]{3,9})[\s\-,.']*(\d{4}|\d{2})(?!\d)")
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")


def parse_date(text: str) -> str | None:
    """Return ISO date (Indian day-first convention) or None."""
    for rx, kind in ((_DATE_ISO, "iso"), (_DATE_NUM, "num"), (_DATE_TXT, "txt")):
        for m in rx.finditer(text or ""):
            try:
                if kind == "iso":
                    y, mo, d = int(m[1]), int(m[2]), int(m[3])
                elif kind == "num":
                    d, mo, y = int(m[1]), int(m[2]), int(m[3])
                else:
                    mo = _MONTHS.get(m[2][:3].lower())
                    if not mo:
                        continue
                    d, y = int(m[1]), int(m[3])
                if y < 100:
                    y += 2000
                return date(y, mo, d).isoformat()
            except ValueError:
                continue
    return None


def _strip_dates(text: str) -> str:
    for rx in (_DATE_ISO, _DATE_NUM, _DATE_TXT):
        text = rx.sub(" ", text)
    return text


def numbers_in(text: str) -> list[float]:
    """Money-like numbers in a line, skipping dates and percentages."""
    t = _strip_dates(text)
    out = []
    for m in re.finditer(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", t):
        if t[m.end():].lstrip().startswith("%"):
            continue
        try:
            out.append(float(m.group().replace(",", "")))
        except ValueError:
            pass
    return out


def _fmt(n: float) -> str:
    return f"{n:.2f}"


def find_gstins(rows: list[Row]):
    found = []
    for r in rows:
        txt = r.text.upper().replace(" ", "")
        for m in re.finditer(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]", txt):
            g = m.group()
            if not GSTIN_RE.match(g):
                continue
            if is_gstin(g):
                found.append((g, r.score))
            else:  # last char misread: repair check digit but lower confidence
                found.append((g[:14] + gstin_check_char(g[:14]), r.score * 0.6))
    return found


# Words that mark a business name rather than a person's name.
_COMPANY_WORDS = re.compile(
    r"\b(PVT|PRIVATE|LTD|LIMITED|LLP|INC|CORP|CORPORATION|COMPANY|CO\.|ENTERPRISES?|SOLUTIONS|TECHNOLOGIES|"
    r"TECHNOLOGY|INFOTECH|SOFTWARE|SYSTEMS|SERVICES|CONSULTANCY|CONSULTANTS|CONSULTING|AGENCY|AGENCIES|"
    r"TRADERS|TRADING|INDUSTRIES|LABS|STUDIOS?|ACADEMY|INSTITUTE|FOUNDATION|TRUST|SOCIETY|ASSOCIATES|"
    r"GROUP|VENTURES|MEDIA|NETWORKS|INTERNATIONAL|GLOBAL|M/S)(?![A-Za-z])", re.I)
# Where the buyer's (our) part of the invoice starts; the seller is above it.
_BUYER_LABEL = re.compile(r"\b(bill(ed)?\s*to|ship(ped)?\s*to|buyer|customer|invoice\s*to|recipient|"
                          r"consignee|details\s*of\s*receiver)\b", re.I)
_TABLE_START = re.compile(r"\b(description|particulars|s\.?\s*no|sl\.?\s*no|item|qty|quantity|hsn|sac)\b", re.I)


def partner_type_from_invoice(rows: list[Row], our_names: set | None = None):
    """Company if the seller's part of the invoice shows a business name, else Individual.

    Returns a _field(...) or None for an empty invoice. Only the seller's part is read
    (above 'Bill To' / the item table), and lines with our own company names are skipped."""
    if not rows:
        return None
    our = [n.lower() for n in (our_names or set()) if n]
    end = next((i for i, r in enumerate(rows) if _BUYER_LABEL.search(r.text) or _TABLE_START.search(r.text)),
               min(len(rows), 8))
    for r in rows[:max(end, 1)]:
        low = r.text.lower()
        if any(n in low for n in our):
            continue
        m = _COMPANY_WORDS.search(r.text)
        if m:
            return _field("Company", r.score * 0.95, f'Company name on the invoice: "{r.text.strip()[:60]}"')
    # no business name found: a person. Lower confidence so the user confirms it.
    return _field("Individual", 0.7, "No company name found on the invoice — please confirm")


# What kind of document was uploaded -> PR Type.
_ECOMMERCE = re.compile(r"\b(amazon|flipkart|meesho|myntra|ajio|nykaa|jiomart|snapdeal|tata\s*cliq|"
                        r"sold\s*by|order\s*(id|no|number|#)|ordered\s*through)\b", re.I)
_QUOTATION = re.compile(r"\b(quotation|quote|proforma|pro[\s-]*forma|estimate)\b", re.I)
_INVOICE = re.compile(r"\b(invoice|bill\s*of\s*supply|bill)\b", re.I)


def pr_type_from_document(rows: list[Row]):
    """E-commerce if it is an online-store order invoice, Quotation if the heading says
    quotation / proforma / estimate, Invoice if it says invoice / bill. None if unclear."""
    head = rows[:8]  # the title is at the top; "as per our quotation" further down must not count
    for r in rows:
        if _ECOMMERCE.search(r.text):
            return _field("E-commerce", r.score * 0.9, f'Online order: "{r.text.strip()[:60]}"')
    for r in head:
        if _QUOTATION.search(r.text):
            return _field("Quotation", r.score * 0.95, f'Document says: "{r.text.strip()[:60]}"')
    for r in rows:
        if _INVOICE.search(r.text):
            return _field("Invoice", r.score * 0.95)
    return None


def parse_invoice(rows: list[Row], vendor_pan: str | None = None, company_gstins: set | None = None,
                  our_names: set | None = None) -> dict:
    fields = {}
    company_gstins = company_gstins or set()
    pt = partner_type_from_invoice(rows, our_names)
    if pt:
        fields["partner_type"] = pt
    kind = pr_type_from_document(rows)
    if kind:
        fields["pr_type"] = kind

    inv, isc = find_label(rows, r"\b(invoice|inv|bill|quotation|quote)\.?\s*(no|number|num|#)\b\.?\s*[:#]?",
                          r"([A-Za-z0-9][A-Za-z0-9/\-_.]*\d[A-Za-z0-9/\-_.]*)")
    if inv:
        fields["invoice_number"] = _field(inv.strip("."), isc)

    d, dsc = None, 0.0
    lab = re.compile(r"\b(invoice|inv|bill)?\.?\s*date\b", re.I)
    for i, r in enumerate(rows):
        if lab.search(r.text) and not re.search(r"due\s*date|birth", r.text, re.I):
            for text, score in [(r.text, r.score)] + [(x.text, x.score) for x in rows[i + 1:i + 2]]:
                d = parse_date(text)
                if d:
                    dsc = score
                    break
            if d:
                break
    if not d:
        for r in rows:
            d = parse_date(r.text)
            if d:
                dsc = r.score * 0.7
                break
    if d:
        fields["invoice_date"] = _field(d, dsc)

    total_labels = [r"grand\s*total", r"total\s*amount", r"amount\s*payable", r"net\s*payable",
                    r"invoice\s*total", r"total\s*due", r"balance\s*due", r"net\s*amount",
                    r"(?<!sub)(?<!sub )\btotal\b(?!\s*tax)"]
    for lab_re in total_labels:
        found = None
        for i in range(len(rows) - 1, -1, -1):  # totals are usually near the bottom
            if re.search(lab_re, rows[i].text, re.I):
                nums = numbers_in(re.split(lab_re, rows[i].text, flags=re.I)[-1])
                if not nums and i + 1 < len(rows):
                    nums = numbers_in(rows[i + 1].text)[:1]
                if nums and nums[-1] > 0:
                    found = (nums[-1], rows[i].score)
                    break
        if found:
            fields["amount"] = _field(_fmt(found[0]), found[1])
            break

    # ---- GST (only if charged)
    gstins = [(g, s) for g, s in find_gstins(rows) if g not in company_gstins]
    match = next(((g, s) for g, s in gstins if vendor_pan and g[2:12] == vendor_pan), None)
    if match:
        fields["gst_number"] = _field(*match)
    elif gstins:
        g, s = gstins[0]
        if vendor_pan:  # a GSTIN exists but isn't the vendor's — make the user check it
            fields["gst_number"] = _field(g, s * 0.5, "GSTIN does not contain the vendor's PAN")
        else:
            fields["gst_number"] = _field(g, s)

    rates, amounts = {}, {}
    for r in rows:
        if re.search(r"GSTIN|GST\s*(no|number|reg)", r.text, re.I):
            continue
        m = re.search(r"\b(IGST|CGST|SGST|UTGST|GST)\b", r.text, re.I)
        if not m:
            continue
        kind = m.group(1).upper().replace("UTGST", "SGST")
        pct = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", r.text)
        if pct and kind not in rates:
            rates[kind] = (float(pct.group(1)), r.score)
        nums = numbers_in(r.text[m.end():])
        if nums and kind not in amounts and nums[-1] > 0:
            amounts[kind] = (nums[-1], r.score)

    rate = amt = None
    if "IGST" in rates or "IGST" in amounts:
        rate, amt = rates.get("IGST"), amounts.get("IGST")
    elif "CGST" in rates or "SGST" in rates or "CGST" in amounts:
        c, s = rates.get("CGST"), rates.get("SGST")
        if c and s:
            rate = (c[0] + s[0], min(c[1], s[1]))
        elif c or s:
            x = c or s
            rate = (x[0] * 2, x[1] * 0.7)  # assume CGST = SGST
        ca, sa = amounts.get("CGST"), amounts.get("SGST")
        if ca and sa:
            amt = (ca[0] + sa[0], min(ca[1], sa[1]))
        elif ca or sa:
            x = ca or sa
            amt = (x[0] * 2, x[1] * 0.7)
    else:
        rate, amt = rates.get("GST"), amounts.get("GST")
    if rate:
        fields["gst_rate"] = _field(f"{rate[0]:g}", rate[1])
    if amt:
        fields["gst_amount"] = _field(_fmt(amt[0]), amt[1])
    return {"fields": fields, "extra": {}}


PARSERS = {
    "pan": parse_pan,
    "aadhaar": parse_aadhaar,
    "passbook": parse_passbook,
    "invoice": parse_invoice,
}
