"""Approval workflow: budget line number from the budget team's reply, then the manager's decision."""
import re
from datetime import datetime, timedelta, timezone

import pytest

from backend import workflow as W
from backend.mailer import LogMailer, Reply

SETTINGS = {"approval.budget_team_email": "Budget@Example.com", "approval.manager_email": "manager@example.com"}


class MemoryStore:
    """In-memory stand-in for the database methods the workflow uses (backend/repo.py)."""

    def __init__(self):
        self.prs, self.events, self.state = {}, [], {}

    def add_pr(self, pr_id, **fields):
        self.prs[pr_id] = {"id": pr_id, "status": "Submitted", "ref": None, "approval_token": None,
                           "budget_line_no": None, "status_note": None, **fields}

    def get_pr(self, id=None, ref=None, token=None):
        for p in self.prs.values():
            if (id and p["id"] == id) or (ref and p["ref"] == ref) or (token and p["approval_token"] == token):
                return dict(p)
        return None

    def update_pr(self, pr_id, fields):
        self.prs[pr_id].update(fields)

    def add_event(self, pr_id, kind, detail):
        self.events.append((pr_id, kind, detail))

    def list_prs(self):
        return [{**{k: v for k, v in p.items() if k != "approval_token"},
                 "events": [{"kind": k, "detail": d} for i, k, d in self.events if i == p["id"]]}
                for p in self.prs.values()]

    def get_state(self, key):
        return self.state.get(key)

    def set_state(self, key, value):
        self.state[key] = value


class FailingMailer(LogMailer):
    def send(self, to, subject, html):
        raise RuntimeError("SMTP down")


def new_pr(store, **over):
    store.add_pr("p1", vendor_name="Sample Solutions Pvt Ltd", amount=118000, purpose="Lab kits",
                 po_description="10 Arduino kits", requester_name="Harini V", requester_email="harini@example.com",
                 **over)
    return store


def reply(ref, text, sender="budget@example.com", minutes=1):
    at = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    return Reply("m1", sender, f"RE: [PR {ref}] Budget line number needed", at, text)


# ----------------------------------------------------------------------------- reading replies
@pytest.mark.parametrize("text,expected", [
    ("BL-2026-014", "BL-2026-014"),
    ("Hi team,\n\n4521\n\nThanks", "4521"),
    ("Hello,\nBudget line no: BL/26/77.\nRegards", "BL/26/77"),
    ("Please use budget line number 99812 for this.", "99812"),
    ("Hi, will check and revert", None),
    ("Approved from our side\n\nFrom: PR app\nSent: today\n[PR ABCD2345] 123", None),   # quoted text ignored
    ("> 123\nnothing here", None),
])
def test_parse_budget_reply(text, expected):
    assert W.parse_budget_reply(text) == expected


def test_money_is_indian_format():
    assert W._money(1180000) == "₹11,80,000" and W._money("8400.5") == "₹8,400.50"


# ----------------------------------------------------------------------------- the flow
def test_full_flow_reply_then_approve():
    store, mail = new_pr(MemoryStore()), LogMailer()
    pr = W.start(store, mail, SETTINGS, "p1")
    assert pr["status"] == W.AWAITING_BUDGET and re.fullmatch(r"[A-Z0-9]{8}", pr["ref"])
    assert mail.outbox[-1]["to"] == "budget@example.com" and f"[PR {pr['ref']}]" in mail.outbox[-1]["subject"]

    mail.inbox.append(reply(pr["ref"], "Hi,\nBL-2026-0042\nThanks"))
    assert W.check_mailbox(store, mail, SETTINGS) == {"read": 1, "filled": 1, "unclear": 0}
    pr = store.get_pr(id="p1")
    assert pr["status"] == W.AWAITING_APPROVAL and pr["budget_line_no"] == "BL-2026-0042"
    mgr = mail.outbox[-1]
    assert mgr["to"] == "manager@example.com" and "BL-2026-0042" in mgr["subject"]
    assert f"/approve/{pr['approval_token']}?action=approve" in mgr["html"]

    with pytest.raises(W.WorkflowError):
        W.decide(store, mail, SETTINGS, pr["approval_token"], approve=False, note="")  # reason needed
    pr = W.decide(store, mail, SETTINGS, pr["approval_token"], approve=True)
    assert pr["status"] == W.APPROVED and pr["decided_by"] == "manager@example.com"
    assert mail.outbox[-1]["to"] == "harini@example.com" and "approved" in mail.outbox[-1]["subject"]
    with pytest.raises(W.WorkflowError):
        W.decide(store, mail, SETTINGS, pr["approval_token"], approve=False, note="late")  # only once


def test_reject_records_reason_and_tells_requester():
    store, mail = new_pr(MemoryStore(), budget_line_no="BL-1"), LogMailer()
    pr = W.start(store, mail, SETTINGS, "p1")
    assert pr["status"] == W.AWAITING_APPROVAL  # typed on the form: budget step skipped
    pr = W.decide(store, mail, SETTINGS, pr["approval_token"], approve=False, note="Too expensive")
    assert pr["status"] == W.REJECTED and pr["decision_note"] == "Too expensive"
    assert "rejected" in mail.outbox[-1]["subject"] and "Too expensive" in mail.outbox[-1]["html"]


def test_unclear_or_foreign_replies_do_not_fill_the_number():
    store, mail = new_pr(MemoryStore()), LogMailer()
    ref = W.start(store, mail, SETTINGS, "p1")["ref"]
    mail.inbox += [reply(ref, "4521", sender="someone@else.com"),           # not the budget team
                   reply("ZZZZ9999", "4521", minutes=2),                     # unknown PR
                   reply(ref, "Will revert tomorrow", minutes=3)]            # no number
    assert W.check_mailbox(store, mail, SETTINGS) == {"read": 3, "filled": 0, "unclear": 1}
    pr = store.get_pr(id="p1")
    assert pr["status"] == W.AWAITING_BUDGET and pr["budget_reply"] == "Will revert tomorrow"
    assert "Enter it by hand" in pr["status_note"]
    assert store.state["mail.last_received"]  # next check starts after these
    pr = W.set_budget_line(store, mail, SETTINGS, ref, " 4521 ")  # entered by hand on the approvals page
    assert pr["status"] == W.AWAITING_APPROVAL and pr["budget_line_no"] == "4521" and pr["status_note"] is None
    with pytest.raises(W.WorkflowError):
        W.set_budget_line(store, mail, SETTINGS, ref, "9999")  # already past this step


def test_email_problems_keep_the_pr_and_can_be_resent():
    store = new_pr(MemoryStore())
    pr = W.start(store, FailingMailer(), SETTINGS, "p1")
    assert pr["status"] == W.AWAITING_BUDGET and pr["status_note"].startswith("Email not sent")
    mail = LogMailer()
    pr = W.resend(store, mail, SETTINGS, pr["ref"])
    assert pr["status_note"] is None and len(mail.outbox) == 1

    store2 = new_pr(MemoryStore())
    pr = W.start(store2, LogMailer(), {}, "p1")  # no addresses set
    assert "approval.budget_team_email" in pr["status_note"]


def test_bad_budget_line_and_unknown_token():
    store, mail = new_pr(MemoryStore()), LogMailer()
    ref = W.start(store, mail, SETTINGS, "p1")["ref"]
    with pytest.raises(W.WorkflowError):
        W.set_budget_line(store, mail, SETTINGS, ref, "BL 12; drop")
    with pytest.raises(W.WorkflowError):
        W.decide(store, mail, SETTINGS, "not-a-token", approve=True)
