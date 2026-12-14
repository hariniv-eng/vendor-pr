// Mirrors backend/validators.py for live feedback. The server re-checks on submit.
(function () {
  const GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";

  function normalizePhone(s) {
    s = (s || "").replace(/[\s\-()]/g, "");
    if (s.startsWith("+91")) s = s.slice(3);
    else if (s.startsWith("91") && s.length === 12) s = s.slice(2);
    else if (s.startsWith("0") && s.length === 11) s = s.slice(1);
    return s;
  }

  function gstinCheckChar(first14) {
    let total = 0;
    for (let i = 0; i < 14; i++) {
      const p = GST_CHARS.indexOf(first14[i]) * (i % 2 === 0 ? 1 : 2);
      total += Math.floor(p / 36) + (p % 36);
    }
    return GST_CHARS[(36 - (total % 36)) % 36];
  }

  const num = (s) => {
    const n = parseFloat(String(s).replace(/,/g, ""));
    return /^\s*[\d,]+(\.\d+)?\s*$/.test(String(s)) ? n : NaN;
  };

  const rules = {
    pan: [(s) => /^[A-Z]{5}[0-9]{4}[A-Z]$/.test(s), "PAN must look like ABCDE1234F"],
    ifsc: [(s) => /^[A-Z]{4}0[A-Z0-9]{6}$/.test(s), "IFSC must look like ABCD0123456 (5th character is 0)"],
    pin: [(s) => /^[1-9][0-9]{5}$/.test(s), "PIN code must be 6 digits and not start with 0"],
    phone: [(s) => /^[6-9][0-9]{9}$/.test(normalizePhone(s)), "Enter a 10-digit Indian mobile number starting with 6–9"],
    email: [(s) => /^[^\s@]+@[^\s@]+\.[A-Za-z]{2,}$/.test(s), "Enter a valid email address"],
    gstin: [(s) => /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(s) && gstinCheckChar(s.slice(0, 14)) === s[14],
      "GSTIN format or check digit is invalid"],
    account_no: [(s) => /^[0-9]{9,18}$/.test(s), "Account number must be 9–18 digits"],
    amount: [(s) => num(s) > 0, "Enter an amount greater than 0"],
    gst_rate: [(s) => num(s) > 0 && num(s) <= 28, "GST rate must be between 0 and 28"],
    date: [(s) => /^\d{4}-\d{2}-\d{2}$/.test(s) && !isNaN(new Date(s)), "Enter a valid date"],
    quantity: [(s) => /^\s*\d+(\.\d{1,2})?\s*$/.test(String(s)) && num(s) > 0 && num(s) <= 100000,
      "Enter a quantity greater than 0 (up to 2 decimals)"],
  };

  // Order-insensitive name similarity 0..1 (Dice coefficient on letter pairs).
  function nameSimilarity(a, b) {
    const norm = (s) => (s || "").toUpperCase().match(/[A-Z]+/g)?.sort().join(" ") || "";
    const x = norm(a), y = norm(b);
    if (!x || !y) return 0;
    if (x === y) return 1;
    const pairs = (s) => { const m = new Map(); for (let i = 0; i < s.length - 1; i++) { const p = s.slice(i, i + 2); m.set(p, (m.get(p) || 0) + 1); } return m; };
    const px = pairs(x), py = pairs(y);
    let inter = 0;
    for (const [p, c] of px) inter += Math.min(c, py.get(p) || 0);
    return (2 * inter) / (x.length - 1 + y.length - 1);
  }

  window.V = { rules, normalizePhone, nameSimilarity };
})();
