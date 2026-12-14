"""Format validators. frontend/js/validators.js mirrors these for live feedback;
these Python versions are authoritative (the server re-checks on submit)."""
import re
from datetime import date

PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
PIN_RE = re.compile(r"^[1-9][0-9]{5}$")
PHONE_RE = re.compile(r"^[6-9][0-9]{9}$")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[A-Za-z]{2,}$")
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
ACCOUNT_RE = re.compile(r"^[0-9]{9,18}$")
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def normalize_phone(s: str) -> str:
    s = re.sub(r"[\s\-()]", "", s or "")
    if s.startswith("+91"):
        s = s[3:]
    elif s.startswith("91") and len(s) == 12:
        s = s[2:]
    elif s.startswith("0") and len(s) == 11:
        s = s[1:]
    return s


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        p = _GST_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += p // 36 + p % 36
    return _GST_CHARS[(36 - total % 36) % 36]


def is_pan(s): return bool(PAN_RE.match(s or ""))
def is_ifsc(s): return bool(IFSC_RE.match(s or ""))
def is_pin(s): return bool(PIN_RE.match(s or ""))
def is_phone(s): return bool(PHONE_RE.match(normalize_phone(s)))
def is_email(s): return bool(EMAIL_RE.match(s or ""))
def is_account_no(s): return bool(ACCOUNT_RE.match(s or ""))


def is_gstin(s: str) -> bool:
    s = s or ""
    return bool(GSTIN_RE.match(s)) and gstin_check_char(s[:14]) == s[14]


def _num(s):
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


def is_amount(s):
    n = _num(s)
    return n is not None and n > 0


def is_gst_rate(s):
    n = _num(s)
    return n is not None and 0 < n <= 28


def is_quantity(s):
    n = _num(s)
    return n is not None and 0 < n <= 100000 and bool(re.fullmatch(r"\d+(\.\d{1,2})?", str(s).strip()))


def is_date(s):
    try:
        date.fromisoformat(s or "")
        return True
    except ValueError:
        return False


VALIDATORS = {
    "pan": (is_pan, "PAN must look like ABCDE1234F"),
    "ifsc": (is_ifsc, "IFSC must look like ABCD0123456 (5th character is 0)"),
    "pin": (is_pin, "PIN code must be 6 digits and not start with 0"),
    "phone": (is_phone, "Enter a 10-digit Indian mobile number starting with 6–9"),
    "email": (is_email, "Enter a valid email address"),
    "gstin": (is_gstin, "GSTIN format or check digit is invalid"),
    "account_no": (is_account_no, "Account number must be 9–18 digits"),
    "amount": (is_amount, "Enter an amount greater than 0"),
    "gst_rate": (is_gst_rate, "GST rate must be between 0 and 28"),
    "date": (is_date, "Enter a valid date"),
    "quantity": (is_quantity, "Enter a quantity greater than 0 (up to 2 decimals)"),
}
