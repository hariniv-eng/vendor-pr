"""Approval workflow after a PR is submitted.

  Submitted
    -> Awaiting budget line   email to the budget team; their REPLY gives the budget line number
    -> Awaiting approval      email to the manager with Approve / Reject links
    -> Approved | Rejected    the requester is emailed the decision

The budget line number is the PR number. If it was already typed on the form, the budget
step is skipped. Email problems never lose a PR: it keeps its status with a note, and the
approvals page can resend.
"""
from __future__ import annotations

import html
import logging
import re
import secrets
from datetime import datetime, timezone

from backend import config

log = logging.getLogger("pr-app.workflow")

SUBMITTED = "Submitted"
AWAITING_BUDGET = "Awaiting budget line"
AWAITING_APPROVAL = "Awaiting approval"
APPROVED = "Approved"
REJECTED = "Rejected"

_REF_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
REF_IN_SUBJECT = re.compile(r"\[PR\s+([A-Z0-9]{8})\]", re.I)


class WorkflowError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_ref() -> str:
    return "".join(secrets.choice(_REF_CHARS) for _ in range(8))


def emails(value: str) -> list[str]:
    return [a.strip().lower() for a in (value or "").replace(";", ",").split(",") if a.strip()]


# ----------------------------------------------------------------------------- reading the reply
_QUOTE_START = re.compile(r"^\s*(>|from:|sent:|-{2,}\s*original message|_{5,}|on .{0,80} wrote:)", re.I)
_LABELLED = re.compile(r"budget\s*line\s*(?:no\.?|number|num|#)?\s*(?:is|:|-|=|#)?\s*([A-Za-z0-9][A-Za-z0-9/_.\-]{0,39})", re.I)
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.\-]{0,39}$")


def parse_budget_reply(text: str) -> str | None:
    """Find the budget line number in the budget team's reply.

    Accepts 'Budget line no: BL-2026-014' anywhere in the new part of the reply, or a line
    that is only the number (e.g. '4521'). Greetings and the quoted original are ignored.
    Returns None when no number can be found (the PR then shows the reply for a manual entry)."""
    lines = []
    for line in (text or "").splitlines():
        if _QUOTE_START.match(line):
            break  # quoted original email starts here
        if line.strip():
            lines.append(line.strip())
    body = "\n".join(lines)
    for m in _LABELLED.finditer(body):
        val = m.group(1).rstrip(".-/")
        if any(c.isdigit() for c in val):
            return val
    for line in lines[:6]:
        val = line.rstrip(" .,;:!")
        if _TOKEN.match(val) and any(c.isdigit() for c in val):
            return val
    return None


# ----------------------------------------------------------------------------- email content
def _money(value) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    whole, frac = f"{n:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail]) + ("" if frac == "00" else "." + frac)


def _summary_table(pr: dict) -> str:
    rows = [("Vendor", pr.get("vendor_name")), ("Amount", _money(pr.get("amount"))),
            ("PR type", pr.get("pr_type")), ("Invoice", f"{pr.get('invoice_number') or ''} · {pr.get('invoice_date') or ''}"),
            ("Description", pr.get("po_description")), ("Purpose", pr.get("purpose")),
            ("Payment terms", pr.get("payment_terms")), ("Budget period", pr.get("budget_period")),
            ("Raised by", f"{pr.get('requester_name') or ''} ({pr.get('requester_email') or ''})")]
    if pr.get("budget_line_no"):
        rows.insert(0, ("Budget line no. (PR number)", pr["budget_line_no"]))
    cells = "".join(f'<tr><td style="padding:4px 12px 4px 0;color:#64748b">{html.escape(k)}</td>'
                    f'<td style="padding:4px 0"><b>{html.escape(str(v or "—"))}</b></td></tr>' for k, v in rows)
    return f'<table style="border-collapse:collapse;font:14px Arial,sans-serif">{cells}</table>'


def budget_request_email(pr: dict) -> tuple[str, str]:
    subject = f"[PR {pr['ref']}] Budget line number needed — {pr.get('vendor_name')} — {_money(pr.get('amount'))}"
    body = (f'<div style="font:14px Arial,sans-serif">'
            f"<p>Hello,</p><p>A purchase requisition needs a <b>budget line number</b>.</p>"
            f"{_summary_table(pr)}"
            f"<p><b>Please reply to this email with the budget line number on the first line</b> "
            f"(for example <code>BL-2026-014</code>). Keep <b>[PR {pr['ref']}]</b> in the subject.</p>"
            f'<p style="color:#64748b;font-size:12px">Sent by the Vendor PR app.</p></div>')
    return subject, body


def approval_request_email(pr: dict) -> tuple[str, str]:
    base = config.app_base_url()
    link = f"{base}/approve/{pr['approval_token']}"
    subject = (f"[PR {pr['ref']}] Approval needed — {pr.get('vendor_name')} — {_money(pr.get('amount'))}"
               f" — Budget line {pr.get('budget_line_no')}")
    btn = ('display:inline-block;padding:10px 18px;border-radius:6px;color:#fff;text-decoration:none;'
           'font:bold 14px Arial,sans-serif;margin-right:8px')
    body = (f'<div style="font:14px Arial,sans-serif">'
            f"<p>Hello,</p><p>Please approve or reject this purchase requisition.</p>{_summary_table(pr)}"
            f'<p style="margin:20px 0"><a href="{link}?action=approve" style="{btn};background:#16a34a">Approve</a>'
            f'<a href="{link}?action=reject" style="{btn};background:#dc2626">Reject</a></p>'
            f'<p style="color:#64748b;font-size:12px">Each button opens a page where you confirm. '
            f"Do not forward this email: anyone with these links can decide on the PR.</p></div>")
    return subject, body


def decision_email(pr: dict) -> tuple[str, str]:
    word = "approved" if pr["status"] == APPROVED else "rejected"
    subject = f"[PR {pr['ref']}] Your PR was {word} — {pr.get('vendor_name')} — {_money(pr.get('amount'))}"
    note = f"<p>Note from the approver: <i>{html.escape(pr['decision_note'])}</i></p>" if pr.get("decision_note") else ""
    body = (f'<div style="font:14px Arial,sans-serif"><p>Hello {html.escape(pr.get("requester_name") or "")},</p>'
            f"<p>Your purchase requisition was <b>{word}</b>.</p>{note}{_summary_table(pr)}</div>")
    return subject, body


# ----------------------------------------------------------------------------- steps
def _send(store, mailer, pr: dict, to: str, subject: str, body: str, kind: str) -> bool:
    try:
        if not to:
            raise WorkflowError("no recipient email address is set")
        mailer.send(to, subject, body)
    except Exception as e:  # the PR stays saved; the approvals page shows the note and can resend
        log.warning("Email '%s' for PR %s failed: %s", kind, pr.get("ref"), e)
        store.update_pr(pr["id"], {"status_note": f"Email not sent: {e}"})
        store.add_event(pr["id"], "email_failed", f"{kind}: {e}")
        return False
    store.update_pr(pr["id"], {"status_note": None})
    store.add_event(pr["id"], "email_sent", f"{kind} → {to}")
    return True


def start(store, mailer, settings: dict, pr_id: str) -> dict:
    """Called right after a PR is saved."""
    store.update_pr(pr_id, {"ref": new_ref(), "approval_token": secrets.token_urlsafe(24), "status": SUBMITTED})
    store.add_event(pr_id, "submitted", None)
    pr = store.get_pr(id=pr_id)
    if pr.get("budget_line_no"):
        store.add_event(pr_id, "budget_line", f"{pr['budget_line_no']} (typed on the form)")
        return request_approval(store, mailer, settings, pr)
    return request_budget_line(store, mailer, settings, pr)


def request_budget_line(store, mailer, settings: dict, pr: dict) -> dict:
    store.update_pr(pr["id"], {"status": AWAITING_BUDGET, "budget_requested_at": now()})
    pr = store.get_pr(id=pr["id"])
    to = ", ".join(emails(settings.get("approval.budget_team_email", "")))
    if not to:
        store.update_pr(pr["id"], {"status_note": "No budget team email is set (setting approval.budget_team_email)"})
    else:
        _send(store, mailer, pr, to, *budget_request_email(pr), kind="budget line request")
    return store.get_pr(id=pr["id"])


def set_budget_line(store, mailer, settings: dict, ref: str, number: str, how: str = "entered manually",
                    reply_text: str | None = None) -> dict:
    pr = store.get_pr(ref=ref)
    if not pr:
        raise WorkflowError("PR not found")
    if pr["status"] not in (SUBMITTED, AWAITING_BUDGET):
        raise WorkflowError(f"This PR is already '{pr['status']}'")
    number = (number or "").strip()
    if not _TOKEN.match(number):
        raise WorkflowError("Budget line number: letters, digits and - / _ . only, up to 40 characters")
    fields = {"budget_line_no": number, "budget_received_at": now(), "status_note": None}
    if reply_text is not None:
        fields["budget_reply"] = reply_text[:4000]
    store.update_pr(pr["id"], fields)
    store.add_event(pr["id"], "budget_line", f"{number} ({how})")
    return request_approval(store, mailer, settings, store.get_pr(id=pr["id"]))


def request_approval(store, mailer, settings: dict, pr: dict) -> dict:
    store.update_pr(pr["id"], {"status": AWAITING_APPROVAL, "approval_requested_at": now()})
    pr = store.get_pr(id=pr["id"])
    to = ", ".join(emails(settings.get("approval.manager_email", "")))
    if not to:
        store.update_pr(pr["id"], {"status_note": "No manager email is set (setting approval.manager_email)"})
    else:
        _send(store, mailer, pr, to, *approval_request_email(pr), kind="approval request")
    return store.get_pr(id=pr["id"])


def decide(store, mailer, settings: dict, token: str, approve: bool, note: str = "") -> dict:
    pr = store.get_pr(token=token)
    if not pr:
        raise WorkflowError("This approval link is not valid.")
    if pr["status"] != AWAITING_APPROVAL:
        raise WorkflowError(f"This PR is already '{pr['status']}'.")
    note = (note or "").strip()[:1000]
    if not approve and not note:
        raise WorkflowError("Please give a reason for rejecting.")
    status = APPROVED if approve else REJECTED
    store.update_pr(pr["id"], {"status": status, "decided_at": now(), "status_note": None,
                               "decided_by": ", ".join(emails(settings.get("approval.manager_email", ""))) or "manager",
                               "decision_note": note or None})
    store.add_event(pr["id"], status.lower(), note or None)
    pr = store.get_pr(id=pr["id"])
    if pr.get("requester_email"):
        _send(store, mailer, pr, pr["requester_email"], *decision_email(pr), kind="decision to requester")
    return store.get_pr(id=pr["id"])


def resend(store, mailer, settings: dict, ref: str) -> dict:
    pr = store.get_pr(ref=ref)
    if not pr:
        raise WorkflowError("PR not found")
    if pr["status"] in (SUBMITTED, AWAITING_BUDGET):
        return request_budget_line(store, mailer, settings, pr)
    if pr["status"] == AWAITING_APPROVAL:
        return request_approval(store, mailer, settings, pr)
    raise WorkflowError(f"Nothing to resend: the PR is '{pr['status']}'")


def check_mailbox(store, mailer, settings: dict) -> dict:
    """Read new replies; a reply from the budget team to '[PR XXXXXXXX] ...' fills the budget line number."""
    allowed = set(emails(settings.get("approval.budget_team_email", "")))
    since = store.get_state("mail.last_received")
    replies = mailer.fetch_replies(since)
    done = {"read": len(replies), "filled": 0, "unclear": 0}
    for rep in replies:
        if not since or rep.received > since:
            since = rep.received
        m = REF_IN_SUBJECT.search(rep.subject or "")
        if not m:
            continue
        pr = store.get_pr(ref=m.group(1).upper())
        if not pr or pr["status"] not in (SUBMITTED, AWAITING_BUDGET):
            continue
        if rep.sender.lower() not in allowed:
            store.add_event(pr["id"], "reply_ignored", f"from {rep.sender} (not the budget team)")
            continue
        number = parse_budget_reply(rep.text)
        if number:
            set_budget_line(store, mailer, settings, pr["ref"], number, how=f"reply from {rep.sender}", reply_text=rep.text)
            done["filled"] += 1
        else:
            store.update_pr(pr["id"], {"budget_reply": rep.text[:4000],
                                       "status_note": "Reply received, but no budget line number was found in it. "
                                                      "Enter it by hand."})
            store.add_event(pr["id"], "reply_unclear", rep.text[:300])
            done["unclear"] += 1
    if since:
        store.set_state("mail.last_received", since)
    return done
