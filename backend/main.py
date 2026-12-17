"""Vendor PR app — FastAPI backend. Run:  uvicorn backend.main:app --reload"""
from __future__ import annotations

import html
import json
import logging
import threading
import uuid
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import config, ifsc, workflow
from backend.mailer import LogMailer, Reply, get_mailer
from backend import settings as app_settings
from backend.fields import FIELDS, SECTIONS, UPLOADS
from backend.files import BadFile, sniff
from backend.ocr import engine
from backend.ocr.parsers import PARSERS, UnmaskedAadhaarError
from backend.repo import NotConfigured, get_repo
from backend.service import build_submission
from backend.validators import is_ifsc

log = logging.getLogger("pr-app")


_stop = threading.Event()


def _poll_mailbox_forever():
    """Read the budget team's replies every MAIL_POLL_SECONDS (only when real email is set up)."""
    while not _stop.wait(config.MAIL_POLL_SECONDS):
        try:
            settings, _ = app_settings.load()
            done = workflow.check_mailbox(get_repo(), get_mailer(), settings)
            if done["read"]:
                log.info("Mailbox checked: %s", done)
        except NotConfigured:
            pass
        except Exception:
            log.exception("Mailbox check failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # load OCR models in the background so the first upload is fast
    threading.Thread(target=engine.warm_up, daemon=True).start()
    if config.MAIL_PROVIDER == "graph":
        threading.Thread(target=_poll_mailbox_forever, daemon=True).start()
    yield
    _stop.set()


app = FastAPI(title="Vendor PR", lifespan=lifespan)


def _repo_or_503():
    try:
        return get_repo()
    except NotConfigured as e:
        raise HTTPException(503, str(e))


@app.get("/api/form")
def form_schema():
    return {"sections": SECTIONS, "fields": FIELDS, "uploads": UPLOADS, "ifsc_offline": ifsc.available()}


@app.get("/api/settings")
def get_settings():
    values, source = app_settings.load()
    return {**values, "_source": source}


@app.post("/api/ocr/{doc_type}")
def run_ocr(doc_type: str, file: UploadFile = File(...), vendor_pan: str = Form("")):
    if doc_type not in PARSERS:
        raise HTTPException(404, "Unknown document type")
    data = file.file.read()
    try:
        mime, _ = sniff(data)
        rows = engine.read_rows(data, mime)
    except BadFile as e:
        raise HTTPException(400, str(e))
    except Exception:
        log.exception("OCR failed for %s", doc_type)
        raise HTTPException(400, "Could not read this file. Try a clearer scan or photo.")
    finally:
        del data  # uploads are processed in memory only; nothing is written to disk here

    settings, _ = app_settings.load()  # OCR still works without the database
    try:
        if doc_type == "invoice":
            raw = settings.get("invoice.company_gstins", "")
            company = {g.strip().upper() for g in raw.split(",") if g.strip()}
            names = {n.strip() for n in settings.get("invoice.company_names", "").split(",") if n.strip()}
            result = PARSERS[doc_type](rows, vendor_pan.strip().upper() or None, company, names)
        elif doc_type == "aadhaar":
            strict = settings.get("aadhaar.require_masked", "false").strip().lower() == "true"
            result = PARSERS[doc_type](rows, strict)
        else:
            result = PARSERS[doc_type](rows)
    except UnmaskedAadhaarError as e:
        raise HTTPException(422, str(e))
    return {"doc_type": doc_type, **result, "lines_read": len(rows)}


@app.get("/api/ifsc/{code}")
def ifsc_lookup(code: str):
    code = code.strip().upper()
    if not is_ifsc(code):
        raise HTTPException(400, "Invalid IFSC format")
    addr = ifsc.lookup(code)
    return {"found": bool(addr), "address": addr, "offline_file": ifsc.available()}


@app.post("/api/submit")
def submit(data: str = Form(...),
           pan_file: UploadFile = File(...),
           passbook_file: UploadFile = File(...),
           invoice_file: UploadFile = File(...)):
    try:
        body = json.loads(data)
    except json.JSONDecodeError:
        raise HTTPException(400, "Bad form data")
    repo = _repo_or_503()
    settings, _ = app_settings.load()
    payload, errors = build_submission(body.get("values", {}), body.get("field_meta", {}),
                                       settings, body.get("aadhaar_last4"))

    files = {}
    for doc_type, up in (("pan", pan_file), ("passbook", passbook_file), ("invoice", invoice_file)):
        raw = up.file.read()
        try:
            mime, ext = sniff(raw)
            files[doc_type] = (raw, mime, ext)
        except BadFile as e:
            errors[f"upload_{doc_type}"] = str(e)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)

    folder = f"{payload['vendor']['pan']}/{uuid.uuid4()}"
    uploaded, docs = [], []
    try:
        for doc_type, (raw, mime, ext) in files.items():
            path = f"{folder}/{doc_type}.{ext}"
            repo.upload(path, raw, mime)
            uploaded.append(path)
            docs.append({"doc_type": doc_type, "storage_path": path, "mime_type": mime, "size_bytes": len(raw)})
        payload["documents"] = docs
        result = repo.submit(payload)
    except Exception as e:
        log.exception("Submit failed")
        try:
            repo.remove(uploaded)
        except Exception:
            log.exception("Cleanup of uploaded files failed")
        raise HTTPException(500, f"Could not save the PR: {e}")

    # next phase: budget line number -> manager approval. The PR is saved even if this fails.
    pr = None
    try:
        pr = workflow.start(repo, get_mailer(), settings, result["pr_id"])
    except Exception:
        log.exception("Could not start the approval workflow for PR %s", result["pr_id"])
    return {"ok": True, **result, "ref": (pr or {}).get("ref"), "status": (pr or {}).get("status"),
            "status_note": (pr or {}).get("status_note")}


# ----------------------------------------------------------------------------- approvals
def _workflow_call(fn, *args, **kw):
    repo = _repo_or_503()
    settings, _ = app_settings.load()
    try:
        pr = fn(repo, get_mailer(), settings, *args, **kw)
    except workflow.WorkflowError as e:
        raise HTTPException(409, str(e))
    if isinstance(pr, dict):
        pr.pop("approval_token", None)
    return pr


@app.get("/api/prs")
def list_prs():
    repo = _repo_or_503()
    settings, _ = app_settings.load()
    mailer = get_mailer()
    return {
        "prs": repo.list_prs(),
        "mail": {"provider": mailer.name,
                 "outbox": list(reversed(mailer.outbox[-20:])) if isinstance(mailer, LogMailer) else [],
                 "budget_team_email": settings.get("approval.budget_team_email", ""),
                 "manager_email": settings.get("approval.manager_email", "")},
    }


@app.post("/api/prs/{ref}/budget-line")
def enter_budget_line(ref: str, body: dict = Body(...)):
    return _workflow_call(workflow.set_budget_line, ref.upper(), str(body.get("budget_line_no", "")))


@app.post("/api/prs/{ref}/resend")
def resend_email(ref: str):
    return _workflow_call(workflow.resend, ref.upper())


@app.post("/api/mail/check")
def check_mail():
    try:
        return _workflow_call(workflow.check_mailbox)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Could not read the mailbox: {e}")


@app.post("/api/prs/{ref}/simulate-reply")
def simulate_reply(ref: str, body: dict = Body(...)):
    """Test mode only (MAIL_PROVIDER=log): pretend the budget team replied with this text."""
    mailer = get_mailer()
    if not isinstance(mailer, LogMailer):
        raise HTTPException(404, "Only available while emails are not really sent (MAIL_PROVIDER=log)")
    settings, _ = app_settings.load()
    sender = (workflow.emails(settings.get("approval.budget_team_email", "")) or ["budget-team@example.com"])[0]
    mailer.inbox.append(Reply("sim", sender, f"RE: [PR {ref.upper()}] Budget line number needed",
                              workflow.now(), str(body.get("text", ""))))
    return check_mail()


_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PR approval</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="bg-slate-50 text-slate-800"><main class="max-w-xl mx-auto p-6"><div class="bg-white border border-slate-200 rounded-xl p-6">{body}</div></main></body></html>"""


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.replace("{body}", body), status_code=status)


@app.get("/approve/{token}", response_class=HTMLResponse)
def approval_page(token: str, action: str = "approve"):
    try:
        pr = get_repo().get_pr(token=token)
    except NotConfigured as e:
        return _page(f"<p>{html.escape(str(e))}</p>", 503)
    if not pr:
        return _page('<h1 class="text-lg font-semibold">Link not valid</h1><p class="mt-2">This approval link is not valid.</p>', 404)
    head = (f'<p class="text-xs text-slate-500">PR {html.escape(pr["ref"])} · Budget line '
            f'{html.escape(pr.get("budget_line_no") or "—")}</p>'
            f'<h1 class="text-lg font-semibold">Purchase requisition for your approval</h1>'
            f'<p class="text-sm text-slate-500 mb-4">Raised by {html.escape(pr.get("requester_name") or "—")}</p>'
            f'{workflow._summary_table(pr)}')
    if pr["status"] != workflow.AWAITING_APPROVAL:
        return _page(f'{head}<p class="mt-4 font-semibold">This PR is already {html.escape(pr["status"])}.</p>')
    reject = action == "reject"
    form = (f'<form method="post" class="mt-5 space-y-3"><input type="hidden" name="action" value="{"reject" if reject else "approve"}">'
            f'<label class="block text-sm font-medium">{"Reason for rejecting (required)" if reject else "Comment (optional)"}</label>'
            f'<textarea name="note" rows="3" class="w-full border border-slate-300 rounded p-2" {"required" if reject else ""}></textarea>'
            f'<button class="px-4 py-2 rounded text-white font-semibold {"bg-red-600" if reject else "bg-green-600"}">'
            f'{"Reject PR" if reject else "Approve PR"}</button>'
            f'<a class="ml-3 text-sm text-indigo-700 underline" href="?action={"approve" if reject else "reject"}">'
            f'{"Approve instead" if reject else "Reject instead"}</a></form>')
    return _page(head + form)


@app.post("/approve/{token}", response_class=HTMLResponse)
def approval_submit(token: str, action: str = Form(...), note: str = Form("")):
    try:
        repo = get_repo()
        settings, _ = app_settings.load()
        pr = workflow.decide(repo, get_mailer(), settings, token, approve=(action == "approve"), note=note)
    except NotConfigured as e:
        return _page(f"<p>{html.escape(str(e))}</p>", 503)
    except workflow.WorkflowError as e:
        return _page(f'<h1 class="text-lg font-semibold">Not done</h1><p class="mt-2">{html.escape(str(e))}</p>'
                     f'<p class="mt-3"><a class="text-indigo-700 underline" href="?action={html.escape(action)}">Back</a></p>', 409)
    colour = "text-green-700" if pr["status"] == workflow.APPROVED else "text-red-700"
    return _page(f'<h1 class="text-xl font-semibold {colour}">PR {html.escape(pr["status"].lower())}</h1>'
                 f'<p class="mt-2">PR {html.escape(pr["ref"])} — {html.escape(pr.get("vendor_name") or "")}. '
                 f"The requester has been emailed. You can close this page.</p>")


app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
