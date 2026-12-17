// Approvals page: one card per submitted PR. Refreshes itself every 30 seconds.
(function () {
  "use strict";
  const $ = (sel, el = document) => el.querySelector(sel);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  const STATUS = {
    "Submitted":            { tone: "bg-slate-100 text-slate-700",   step: 0 },
    "Awaiting budget line": { tone: "bg-amber-100 text-amber-800",   step: 1 },
    "Awaiting approval":    { tone: "bg-blue-100 text-blue-800",     step: 2 },
    "Approved":             { tone: "bg-emerald-100 text-emerald-800", step: 3 },
    "Rejected":             { tone: "bg-red-100 text-red-800",       step: 3 },
  };
  const TABS = [
    ["all", "All", () => true],
    ["waiting", "Waiting", (p) => p.status !== "Approved" && p.status !== "Rejected"],
    ["approved", "Approved", (p) => p.status === "Approved"],
    ["rejected", "Rejected", (p) => p.status === "Rejected"],
  ];
  const EVENT_TEXT = {
    submitted: "Submitted", email_sent: "Email sent", email_failed: "Email failed", budget_line: "Budget line no.",
    reply_unclear: "Reply without a number", reply_ignored: "Reply ignored", approved: "Approved", rejected: "Rejected",
  };
  const S = { prs: [], mail: {}, tab: "waiting", q: "" };

  const money = (v) => v == null || v === "" ? "—"
    : "₹" + Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 });
  const when = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "";

  function banner(text, tone) {
    const b = $("#banner");
    if (!text) { b.className = "hidden"; return; }
    const tones = { red: "border-red-300 bg-red-50 text-red-800", amber: "border-amber-300 bg-amber-50 text-amber-900",
                    green: "border-emerald-300 bg-emerald-50 text-emerald-900" };
    b.className = `rounded-lg border px-4 py-3 text-sm ${tones[tone] || tones.amber}`;
    b.textContent = text;
  }

  async function api(path, opts = {}) {
    const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || `Request failed (${r.status})`);
    return d;
  }

  async function load() {
    try {
      const d = await api("/api/prs");
      S.prs = d.prs; S.mail = d.mail;
      if ($("#banner").dataset.sticky !== "1") banner("");
      render();
    } catch (e) {
      banner(e.message, "red");
    }
  }

  // ------------------------------------------------------------------ rendering
  function render() {
    renderMailStatus();
    renderTabs();
    const q = S.q.toLowerCase();
    const filter = TABS.find((t) => t[0] === S.tab)[2];
    const list = S.prs.filter(filter).filter((p) => !q || [p.vendor_name, p.budget_line_no, p.ref, p.requester_name,
      p.po_description, p.purpose, p.invoice_number].some((x) => (x || "").toLowerCase().includes(q)));
    const box = $("#cards");
    box.replaceChildren(...list.map(card));
    const empty = $("#empty");
    empty.classList.toggle("hidden", list.length > 0);
    empty.textContent = S.prs.length ? "No PRs match." : "No PRs yet. Submitted PRs appear here.";
    renderOutbox();
  }

  function renderMailStatus() {
    const box = $("#mail-status");
    box.replaceChildren();
    const m = S.mail;
    const chip = (text, tone) => box.append(el("span", `inline-block mr-2 mb-1 px-2 py-1 rounded ${tone}`, text));
    if (m.provider === "log") chip("Test mode: emails are not sent — they are listed at the bottom of this page", "bg-amber-50 text-amber-900 border border-amber-200");
    else chip(`Emails sent from Microsoft 365 · replies read every few minutes`, "bg-emerald-50 text-emerald-900 border border-emerald-200");
    if (!m.budget_team_email) chip("Budget team email not set (setting approval.budget_team_email)", "bg-red-50 text-red-800 border border-red-200");
    if (!m.manager_email) chip("Manager email not set (setting approval.manager_email)", "bg-red-50 text-red-800 border border-red-200");
    $("#check-mail").classList.toggle("hidden", m.provider !== "graph");
  }

  function renderTabs() {
    $("#tabs").replaceChildren(...TABS.map(([key, label, fn]) => {
      const b = el("button", `px-3 py-1.5 rounded-lg text-sm border ${S.tab === key ? "bg-slate-800 text-white border-slate-800" : "bg-white border-slate-300 hover:bg-slate-100"}`,
                   `${label} (${S.prs.filter(fn).length})`);
      b.addEventListener("click", () => { S.tab = key; render(); });
      return b;
    }));
  }

  function row(label, value, sub) {
    const r = el("div", "flex gap-2 text-sm");
    const v = el("span", "font-medium break-words min-w-0", value || "—");
    if (sub) v.append(el("span", "block text-xs font-normal text-slate-500", sub));
    r.append(el("span", "text-slate-500 w-24 shrink-0", label), v);
    return r;
  }

  function steps(p) {
    const st = STATUS[p.status] || STATUS.Submitted;
    const names = ["Submitted", "Budget line", "Manager", p.status === "Rejected" ? "Rejected" : "Approved"];
    const wrap = el("div", "flex items-center gap-1 text-[11px] text-slate-500");
    names.forEach((n, i) => {
      const done = i < st.step || (i === 3 && st.step === 3);
      const now = i === st.step && st.step < 3;
      const dotTone = done ? (p.status === "Rejected" && i === 3 ? "bg-red-500" : "bg-emerald-500") : now ? "bg-amber-400" : "bg-slate-300";
      const s = el("span", "flex items-center gap-1");
      s.append(el("span", `inline-block w-2 h-2 rounded-full ${dotTone}`), el("span", now ? "font-semibold text-slate-700" : "", n));
      wrap.append(s);
      if (i < 3) wrap.append(el("span", "text-slate-300", "—"));
    });
    return wrap;
  }

  function card(p) {
    const c = el("article", "bg-white border border-slate-200 rounded-xl p-4 flex flex-col gap-3 shadow-sm");
    // header: PR number + status
    const head = el("div", "flex items-start justify-between gap-2");
    const t = el("div");
    t.append(el("div", "text-[11px] uppercase tracking-wide text-slate-500", "PR number"));
    t.append(el("div", `text-lg font-semibold ${p.budget_line_no ? "" : "text-slate-400"}`, p.budget_line_no || "Pending"));
    t.append(el("div", "text-[11px] text-slate-400", `Ref ${p.ref}`));
    head.append(t, el("span", `shrink-0 px-2 py-1 rounded-full text-xs font-medium ${(STATUS[p.status] || STATUS.Submitted).tone}`, p.status));
    c.append(head, steps(p));

    const info = el("div", "space-y-1");
    info.append(row("Description", p.po_description), row("Reason", p.purpose),
                row("Raised by", p.requester_name, p.requester_email),
                row("Vendor", p.vendor_name), row("Amount", money(p.amount)),
                row("Submitted", when(p.created_at)));
    if (p.decided_at) info.append(row(p.status === "Rejected" ? "Rejected" : "Approved", `${when(p.decided_at)} by ${p.decided_by || "manager"}`));
    if (p.decision_note) info.append(row("Note", p.decision_note));
    c.append(info);

    if (p.status_note) c.append(el("p", "text-xs rounded bg-amber-50 border border-amber-200 text-amber-900 px-2 py-1.5", p.status_note));
    if (p.budget_reply && p.status === "Awaiting budget line") {
      const r = el("details", "text-xs");
      r.append(el("summary", "cursor-pointer text-slate-600", "Budget team's reply"), el("pre", "whitespace-pre-wrap mt-1 p-2 bg-slate-50 rounded", p.budget_reply));
      c.append(r);
    }
    c.append(actions(p));

    const h = el("details", "text-xs text-slate-600 mt-auto");
    h.append(el("summary", "cursor-pointer", "History"));
    const ul = el("ul", "mt-1 space-y-0.5");
    for (const e of p.events || []) {
      ul.append(el("li", "", `${when(e.at)} — ${EVENT_TEXT[e.kind] || e.kind}${e.detail ? ": " + e.detail : ""}`));
    }
    h.append(ul);
    c.append(h);
    return c;
  }

  function button(text, cls, fn) {
    const b = el("button", `px-3 py-1.5 rounded-lg text-xs font-medium ${cls}`, text);
    b.type = "button";
    b.addEventListener("click", async () => {
      b.disabled = true;
      try { await fn(); await load(); } catch (e) { banner(e.message, "red"); } finally { b.disabled = false; }
    });
    return b;
  }

  function actions(p) {
    const box = el("div", "space-y-2");
    if (p.status === "Awaiting budget line" || p.status === "Submitted") {
      const f = el("div", "flex gap-2");
      const input = el("input", "field-input !py-1.5 !text-xs");
      input.placeholder = "Enter budget line no. by hand";
      f.append(input, button("Save", "bg-indigo-600 text-white hover:bg-indigo-700", async () => {
        await api(`/api/prs/${p.ref}/budget-line`, { method: "POST", body: JSON.stringify({ budget_line_no: input.value }) });
        banner(`Budget line number saved for ${p.ref}; the manager has been asked to approve.`, "green");
      }));
      box.append(f);
      const r = el("div", "flex flex-wrap gap-2");
      r.append(button("Resend email to budget team", "border border-slate-300 hover:bg-slate-100", async () => {
        await api(`/api/prs/${p.ref}/resend`, { method: "POST" });
        banner("Email sent again.", "green");
      }));
      if (S.mail.provider === "log") {
        r.append(button("Test: simulate a reply", "border border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100", async () => {
          const text = prompt("Pretend the budget team replied with:", "Budget line no: BL-2026-014");
          if (text == null) return;
          const d = await api(`/api/prs/${p.ref}/simulate-reply`, { method: "POST", body: JSON.stringify({ text }) });
          banner(d.filled ? "Reply read: budget line number filled in." : "Reply read, but no number was found in it.", d.filled ? "green" : "amber");
        }));
      }
      box.append(r);
    } else if (p.status === "Awaiting approval") {
      box.append(button("Resend approval email to manager", "border border-slate-300 hover:bg-slate-100", async () => {
        await api(`/api/prs/${p.ref}/resend`, { method: "POST" });
        banner("Approval email sent again.", "green");
      }));
    }
    return box;
  }

  function renderOutbox() {
    const box = $("#outbox");
    const mails = (S.mail.outbox || []);
    box.classList.toggle("hidden", S.mail.provider !== "log" || !mails.length);
    $("#outbox-list").replaceChildren(...mails.map((m) => {
      const d = el("div", "border border-slate-200 rounded-lg p-3");
      d.append(el("div", "text-xs text-slate-500", `${when(m.at)} · to ${m.to}`), el("div", "text-sm font-medium mb-2", m.subject));
      const frame = el("iframe", "w-full h-72 border border-slate-100 rounded bg-white");
      frame.setAttribute("sandbox", "allow-popups allow-popups-to-escape-sandbox");
      frame.srcdoc = m.html.replace(/<a /g, '<a target="_blank" ');
      d.append(frame);
      return d;
    }));
  }

  // ------------------------------------------------------------------ events
  $("#search").addEventListener("input", (e) => { S.q = e.target.value; render(); });
  $("#check-mail").addEventListener("click", async () => {
    try {
      const d = await api("/api/mail/check", { method: "POST" });
      banner(`Mailbox checked: ${d.read} new email(s), ${d.filled} budget line number(s) filled in.`, "green");
      await load();
    } catch (e) { banner(e.message, "red"); }
  });
  const fresh = new URLSearchParams(location.search).get("submitted");
  if (fresh) {
    banner(`PR submitted (ref ${fresh}). The budget team has been asked for the budget line number.`, "green");
    $("#banner").dataset.sticky = "1";
    setTimeout(() => { $("#banner").dataset.sticky = ""; }, 15000);
  }
  load();
  setInterval(load, 30000);
})();
