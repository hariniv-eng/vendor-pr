// Vendor PR form: renders from /api/form, fills from OCR, live red/amber states.
(function () {
  const S = {
    schema: null,
    settings: {},
    settingsOk: false,
    values: {},
    meta: {},          // key -> {source, confidence, confirmed, note}
    serverErrors: {},  // key -> message from the last submit
    files: {},         // doc_type -> File
    uploadState: {},   // doc_type -> "busy" | "done" | "error"
    aadhaar: { name: null, last4: null },
    threshold: 0.85,
  };
  const $ = (sel, el = document) => el.querySelector(sel);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const field = (k) => S.schema.fields.find((f) => f.key === k);

  const SOURCE_BADGE = {
    "ocr:pan": "OCR · PAN", "ocr:aadhaar": "OCR · Aadhaar", "ocr:passbook": "OCR · Passbook",
    "ocr:invoice": "OCR · Invoice", preset: "Fixed · editable", typed: "Typed", derived: "Auto · editable",
    lookup: "IFSC lookup", copy: "Copied · editable", later: "Optional",
  };

  // ------------------------------------------------------------------ init
  async function init() {
    S.schema = await (await fetch("/api/form")).json();
    const r = await fetch("/api/settings");
    if (r.ok) {
      S.settings = await r.json();
      S.settingsOk = true;
      S.threshold = parseFloat(S.settings["ocr.confidence_threshold"] || "0.85");
      if (S.settings._source === "defaults")
        banner("Database not connected — fixed fields use their default values. Saving (Submit) will work once the database is set up.", "amber");
    } else {
      banner("Could not load settings. Fixed values cannot be filled.", "red");
    }
    for (const f of S.schema.fields) {
      S.values[f.key] = "";
      if (f.source === "preset") S.values[f.key] = S.settings[f.preset] ?? "";
    }
    renderUploads();
    renderSections();
    recompute();
  }

  function banner(text, tone) {
    const b = $("#banner");
    b.textContent = text;
    b.className = `rounded-lg border px-4 py-3 text-sm ${tone === "red" ? "bg-red-50 border-red-200 text-red-800" : "bg-amber-50 border-amber-200 text-amber-900"}`;
  }

  // ------------------------------------------------------------------ uploads
  function renderUploads() {
    const box = $("#uploads");
    for (const u of S.schema.uploads) {
      const card = el("label", "upload-card block border-2 border-dashed border-slate-300 rounded-lg p-4 cursor-pointer hover:border-indigo-400 transition");
      card.dataset.doc = u.key;
      card.append(el("div", "font-medium text-sm", u.label));
      card.append(el("div", "status text-xs text-slate-500 mt-1", "Click to choose a file"));
      const input = el("input", "hidden");
      input.type = "file";
      input.accept = ".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png";
      input.addEventListener("change", () => input.files[0] && handleUpload(u.key, input.files[0], card, input));
      card.append(input);
      box.append(card);
    }
  }

  function setCard(card, state, text) {
    card.classList.remove("done", "error", "busy");
    if (state) card.classList.add(state);
    const st = $(".status", card);
    st.textContent = "";
    if (state === "busy") st.append(el("span", "spinner mr-2"));
    st.append(document.createTextNode(text));
    st.className = `status text-xs mt-1 ${state === "error" ? "text-red-700" : state === "done" ? "text-emerald-700" : "text-slate-600"}`;
  }

  async function handleUpload(doc, file, card, input) {
    if (!/\.(pdf|jpe?g|png)$/i.test(file.name)) {
      setCard(card, "error", "Only PDF, JPG or PNG files.");
      input.value = "";
      return;
    }
    S.uploadState[doc] = "busy";
    setCard(card, "busy", `Reading ${file.name}…`);
    recompute();
    const fd = new FormData();
    fd.append("file", file);
    if (doc === "invoice") fd.append("vendor_pan", S.values.pan || "");
    try {
      const r = await fetch(`/api/ocr/${doc}`, { method: "POST", body: fd });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || "Could not read the file.");
      S.files[doc] = file;
      S.uploadState[doc] = "done";
      const n = applyOcr(doc, data);
      setCard(card, "done", `${file.name} — filled ${n} field${n === 1 ? "" : "s"}`);
      if (doc === "aadhaar") {
        const missing = ["address", "post_code"].filter((k) => !data.fields?.[k]);
        const notes = [];
        if (!data.extra?.aadhaar_last4) notes.push("last 4 digits not found");
        if (missing.length) notes.push("address not found — type it below");
        if (data.extra?.aadhaar_unmasked) notes.push("full number seen and discarded; only last 4 kept");
        if (notes.length) setCard(card, "done", `${file.name} — filled ${n} field${n === 1 ? "" : "s"} · ${notes.join(" · ")}`);
      }
    } catch (e) {
      delete S.files[doc];
      S.uploadState[doc] = "error";
      if (doc === "aadhaar") S.aadhaar = { name: null, last4: null };
      setCard(card, "error", e.message);
      input.value = "";
    }
    recompute();
  }

  function applyOcr(doc, data) {
    let n = 0;
    for (const [key, f] of Object.entries(data.fields || {})) {
      if (!field(key)) continue;
      S.values[key] = f.value;
      S.meta[key] = { source: `ocr:${doc}`, confidence: f.confidence, confirmed: false, note: f.note };
      delete S.serverErrors[key];
      n++;
    }
    if (doc === "aadhaar") {
      S.aadhaar = { name: data.extra?.aadhaar_name || null, last4: data.extra?.aadhaar_last4 || null };
      if (S.aadhaar.last4) n++;
    }
    checkNameMatch();
    if (doc === "passbook" && V.rules.ifsc[0](S.values.ifsc_code)) lookupIfsc(S.values.ifsc_code);
    syncInputs();
    return n;
  }

  // Name comes from PAN and must match the Aadhaar name.
  function checkNameMatch() {
    const m = S.meta.vendor_name;
    if (!m || !m.source.startsWith("ocr") || !S.values.vendor_name) return;
    if (!S.aadhaar.name) return;
    const sim = V.nameSimilarity(S.values.vendor_name, S.aadhaar.name);
    if (sim >= 0.85) {
      m.note = "Matches the name on Aadhaar ✓";
    } else {
      m.confidence = Math.min(m.confidence ?? 1, 0.5);
      m.confirmed = false;
      m.note = `Does not match the Aadhaar name "${S.aadhaar.name}" — please check`;
    }
  }

  async function lookupIfsc(code) {
    try {
      const r = await fetch(`/api/ifsc/${encodeURIComponent(code)}`);
      if (!r.ok) return;
      const d = await r.json();
      const src = S.meta.bank_address?.source;
      if (d.found && (!S.values.bank_address || src === "lookup")) {
        S.values.bank_address = d.address;
        S.meta.bank_address = { source: "lookup", note: "From the offline IFSC list" };
      } else if (!d.found && !S.values.bank_address) {
        S.meta.bank_address = { source: "typed", note: d.offline_file ? "IFSC not in the offline list — type the address" : "No offline IFSC file installed — type the address" };
      }
      syncInputs();
      recompute();
    } catch { /* user can type it */ }
  }

  // ------------------------------------------------------------------ form
  // Fields the app fills automatically (derived / copied). All of them can be overwritten.
  // Order matters: later rules read the final value of earlier ones.
  // Partner Type is not here: the invoice reader sets it (Company / Individual) and the user can change it.
  const AUTO_RULES = {
    preferred_bank_account: (v) => v.bank_code || v.bank_account_no || "",
    account_holder_email: (v) => v.email || "",
    pr_vendor_name: (v) => v.vendor_name || "",
    pr_vendor_address: (v) => [v.address, v.address_2, v.city, v.post_code].filter(Boolean).join(", "),
    pr_vendor_contact: (v) => [V.normalizePhone(v.phone_no || ""), v.email].filter(Boolean).join(" / "),
    pr_preferred_bank_account: (v) => v.preferred_bank_account || "",
    purchase_request_amount: (v) => v.amount || "",
    line_amount_excl_vat: (v) => v.amount || "",
    // from Partner Type: Company -> Registered, Individual -> Unregistered (settings gst_vendor_type.*).
    // If Partner Type is not set yet: a GST number on the invoice means Registered.
    gst_vendor_type: (v) => S.settings[`gst_vendor_type.${v.partner_type}`]
      || ((v.gst_number || "").trim() ? "Registered" : (v.invoice_number || v.invoice_date || v.amount) ? "Unregistered" : ""),
    payment_terms: (v) => (v.pr_type && S.settings[`payment_terms.${v.pr_type}`]) || "",
    invoice_received_date: (v) => v.invoice_date || "",
    budget_period: (v) => monthOf(v.invoice_date),
  };
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
                  "October", "November", "December"];
  function monthOf(iso) {
    const m = /^\d{4}-(\d{2})-\d{2}$/.exec(iso || "");
    return m ? MONTHS[parseInt(m[1], 10) - 1] || "" : "";
  }
  const AUTO_KEYS = Object.keys(AUTO_RULES);
  const NUMBER_KEYS = ["amount", "gst_amount", "gst_rate", "purchase_request_amount", "line_amount_excl_vat", "quantity"];
  const isAuto = (k) => AUTO_KEYS.includes(k);
  const userOwns = (k) => S.meta[k]?.source === "typed";  // user overwrote it: stop auto-updating

  // the value a field returns to on "Reset"
  function defaultOf(f) {
    if (f.source === "preset") return S.settings[f.preset] ?? "";
    if (isAuto(f.key)) return S.auto?.[f.key] ?? "";
    return null;
  }

  function renderSections() {
    const root = $("#sections");
    for (const sec of S.schema.sections) {
      const box = el("section", "bg-white rounded-xl border border-slate-200 p-5");
      box.append(el("h2", "text-lg font-semibold mb-4", `${S.schema.sections.indexOf(sec) + 2}. ${sec.title}`));
      const grid = el("div", "grid grid-cols-1 md:grid-cols-2 gap-x-5 gap-y-4");
      let group = null;
      for (const f of S.schema.fields.filter((x) => x.section === sec.key)) {
        if (f.group && f.group !== group) {
          group = f.group;
          grid.append(el("h3", "md:col-span-2 text-sm font-semibold text-slate-700 border-b border-slate-200 pb-1 mt-3 first:mt-0", group));
        }
        grid.append(renderField(f));
      }
      box.append(grid);
      root.append(box);
    }
  }

  function renderField(f) {
    const wrap = el("div", `field ${f.type === "textarea" ? "md:col-span-2" : ""}`);
    wrap.dataset.key = f.key;
    const head = el("div", "flex items-center justify-between mb-1");
    const lab = el("label", "text-sm font-medium");
    lab.htmlFor = `f-${f.key}`;
    lab.textContent = f.label;
    if (f.required === true) lab.append(el("span", "text-red-600 ml-0.5", "*"));
    if (f.required === "gst") lab.append(el("span", "text-slate-400 ml-1 text-xs font-normal", "(if Registered)"));
    head.append(lab, el("span", "badge text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-slate-100 text-slate-500", SOURCE_BADGE[f.source] || f.source));
    wrap.append(head);

    let input;
    if (f.type === "select") {
      input = el("select", "field-input");
      input.append(new Option("Select…", ""));
      for (const o of f.options) input.append(new Option(o, o));
    } else if (f.type === "textarea") {
      input = el("textarea", "field-input");
      input.rows = 3;
    } else {
      input = el("input", "field-input");
      input.type = f.type || "text";
      if (NUMBER_KEYS.includes(f.key)) input.inputMode = "decimal";
    }
    input.id = `f-${f.key}`;
    input.name = f.key;
    if (f.maxlength) input.maxLength = f.maxlength;
    input.addEventListener("input", () => onInput(f, input));
    input.addEventListener("change", () => onInput(f, input));
    wrap.append(input);

    const row = el("div", "flex items-start justify-between gap-2 mt-1 min-h-[1.25rem]");
    row.append(el("p", "msg text-xs"));
    const btn = el("button", "confirm hidden shrink-0 text-xs px-2 py-0.5 rounded border border-amber-500 text-amber-800 bg-amber-50 hover:bg-amber-100", "✓ Confirm");
    btn.type = "button";
    btn.addEventListener("click", () => { S.meta[f.key].confirmed = true; recompute(); });
    row.append(btn);
    if (f.source === "preset" || isAuto(f.key)) {
      input.classList.add("preset-input");
      const reset = el("button", "reset hidden shrink-0 text-xs px-2 py-0.5 rounded border border-indigo-300 text-indigo-700 bg-indigo-50 hover:bg-indigo-100",
                       f.source === "preset" ? "↺ Reset to default" : "↺ Use automatic value");
      reset.type = "button";
      reset.addEventListener("click", () => {
        delete S.serverErrors[f.key];
        if (f.source === "preset") {
          S.values[f.key] = defaultOf(f);
          S.meta[f.key] = { source: "preset" };
        } else {
          delete S.meta[f.key];  // recompute() refills it
        }
        recompute();
        input.value = S.values[f.key] ?? "";
      });
      row.append(reset);
    }
    wrap.append(row);
    if (f.hint) wrap.append(el("p", "hint text-[11px] text-slate-400", f.hint));
    return wrap;
  }

  function onInput(f, input) {
    let v = input.value;
    if (f.upper) {
      v = v.toUpperCase();
      if (input.value !== v) input.value = v;
    }
    if (S.values[f.key] === v) return;
    S.values[f.key] = v;
    delete S.serverErrors[f.key];
    const m = S.meta[f.key];
    if (f.source === "preset") {
      S.meta[f.key] = { source: v === (S.settings[f.preset] ?? "") ? "preset" : "preset-edited" };
    } else if (isAuto(f.key)) {
      S.meta[f.key] = v === (S.auto?.[f.key] ?? "") ? { source: "auto" } : { source: "typed" };
    } else if (m && m.source.startsWith("ocr")) {           // user edited an OCR value: that counts as confirmed
      m.source = "ocr-edited"; m.confirmed = true; m.note = undefined;
    } else {
      S.meta[f.key] = { source: "typed" };
    }
    if (f.key === "ifsc_code" && V.rules.ifsc[0](v)) lookupIfsc(v);
    if (f.key === "start_date" || f.key === "end_date") delete S.serverErrors.end_date;
    if (f.key === "invoice_date" || f.key === "invoice_received_date") delete S.serverErrors.invoice_received_date;
    recompute();
  }

  // ------------------------------------------------------------------ derived values & state
  function recompute() {
    const v = S.values;
    S.auto = {};
    for (const k of AUTO_KEYS) {
      S.auto[k] = AUTO_RULES[k](v);
      if (userOwns(k)) continue;
      v[k] = S.auto[k];
      S.meta[k] = { source: "auto" };
    }
    syncInputs();
    paint();
  }

  function syncInputs() {
    for (const f of S.schema.fields) {
      const input = $(`#f-${f.key}`);
      if (!input) continue;
      if (document.activeElement !== input && input.value !== (S.values[f.key] ?? "")) input.value = S.values[f.key] ?? "";
      if (f.source === "later") input.placeholder = f.placeholder || "Optional — generated by the purchasing application";
    }
  }

  function statusOf(f) {
    const val = (S.values[f.key] ?? "").toString().trim();
    const gstNeeded = f.required === "gst" && S.values.gst_vendor_type === "Registered";
    const required = f.required === true || gstNeeded;
    if (f.source === "preset") {
      const def = S.settings[f.preset] ?? "";
      if (!val) return ["red", def ? `Required — default is "${def}"` : "Required"];
      if (val !== def) return ["edited", def ? `Changed from default "${def}"` : "No default set"];
      return ["ok", ""];
    }
    if (S.serverErrors[f.key]) return ["red", S.serverErrors[f.key]];
    if (required && !val) return ["red", gstNeeded ? "Required for a Registered vendor" : "Required"];
    if (val && f.validator) {
      const [ok, msg] = V.rules[f.validator];
      if (!ok(val)) return ["red", msg];
    }
    if (f.key === "end_date" && val && S.values.start_date && val < S.values.start_date)
      return ["red", "End Date must be on or after the Start Date"];
    if (f.key === "invoice_received_date" && val && S.values.invoice_date && val < S.values.invoice_date)
      return ["red", "Received date cannot be before the invoice date"];
    const m = S.meta[f.key];
    const auto = isAuto(f.key) ? S.auto?.[f.key] : "";
    if (auto && userOwns(f.key) && val !== auto) return ["edited", `Changed from automatic value "${auto}"`];
    if (val && m && m.source.startsWith("ocr:") && typeof m.confidence === "number" && m.confidence < S.threshold && !m.confirmed)
      return ["amber", m.note || `Low OCR confidence (${Math.round(m.confidence * 100)}%) — please confirm`];
    return ["ok", m?.note || ""];
  }

  function paint() {
    let red = 0, amber = 0;
    for (const f of S.schema.fields) {
      const wrap = $(`.field[data-key="${f.key}"]`);
      const [state, msg] = statusOf(f);
      if (state === "red") red++;
      if (state === "amber") amber++;
      wrap.classList.toggle("state-red", state === "red");
      wrap.classList.toggle("state-amber", state === "amber");
      const p = $(".msg", wrap);
      p.textContent = msg;
      p.className = `msg text-xs ${state === "red" ? "text-red-700" : state === "amber" ? "text-amber-700" : state === "edited" ? "text-indigo-700" : "text-slate-500"}`;
      $(".confirm", wrap).classList.toggle("hidden", state !== "amber");
      wrap.classList.toggle("state-edited", state === "edited");
      const reset = $(".reset", wrap);
      const def = defaultOf(f);
      const changed = def !== null && !!def && (S.values[f.key] ?? "") !== def;
      if (reset) reset.classList.toggle("hidden", !changed);
      if (def !== null) $(".badge", wrap).textContent = changed ? "Edited" : (SOURCE_BADGE[f.source] || f.source);
    }
    const missingUploads = S.schema.uploads.filter((u) => S.uploadState[u.key] !== "done");
    const busy = Object.values(S.uploadState).includes("busy");
    const noLast4 = S.uploadState.aadhaar === "done" && !S.aadhaar.last4;

    const parts = [];
    if (missingUploads.length) parts.push(`${missingUploads.length} document${missingUploads.length > 1 ? "s" : ""} to upload`);
    if (noLast4) parts.push("Aadhaar last 4 digits not readable — re-upload a clearer Aadhaar");
    if (red) parts.push(`${red} field${red > 1 ? "s" : ""} missing or invalid`);
    if (amber) parts.push(`${amber} OCR value${amber > 1 ? "s" : ""} to confirm`);
    if (S.serverErrors.aadhaar) parts.push(S.serverErrors.aadhaar);
    const ready = !parts.length && !busy && S.settingsOk;
    const sum = $("#summary");
    sum.textContent = ready ? "All set — ready to submit." : busy ? "Reading a document…" : (parts.join(" · ") || "Waiting for settings…");
    sum.className = `text-sm ${ready ? "text-emerald-700" : "text-slate-600"}`;
    $("#submit-btn").disabled = !ready;
  }

  // ------------------------------------------------------------------ submit
  async function submit(e) {
    e.preventDefault();
    const btn = $("#submit-btn");
    if (btn.disabled) return;
    btn.disabled = true;
    btn.textContent = "Submitting…";
    const fd = new FormData();
    fd.append("data", JSON.stringify({ values: S.values, field_meta: S.meta, aadhaar_last4: S.aadhaar.last4 }));
    fd.append("pan_file", S.files.pan);
    fd.append("passbook_file", S.files.passbook);
    fd.append("invoice_file", S.files.invoice);
    try {
      const r = await fetch("/api/submit", { method: "POST", body: fd });
      const d = await r.json().catch(() => ({}));
      if (r.status === 422 && d.errors) {
        S.serverErrors = d.errors;
        banner("The server found problems — see the fields marked red.", "red");
      } else if (!r.ok) {
        banner(d.detail || "Submit failed.", "red");
      } else if (d.ref) {
        location.href = `/approvals.html?submitted=${encodeURIComponent(d.ref)}`;  // next phase: approvals
        return;
      } else {
        $("#pr-form").classList.add("hidden");
        const ok = $("#success");
        ok.classList.remove("hidden");
        ok.append(el("h2", "text-lg font-semibold", "PR submitted"));
        ok.append(el("p", "text-sm mt-1", `PR ID: ${d.pr_id}`));
        ok.append(el("p", "text-sm", `Vendor ID: ${d.vendor_id}`));
        ok.append(el("p", "text-sm mt-2", "The approval step could not be started automatically — open Approvals to check."));
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    } catch {
      banner("Network error — please try again.", "red");
    }
    btn.textContent = "Submit PR";
    paint();
  }

  $("#pr-form").addEventListener("submit", submit);
  init();
})();
