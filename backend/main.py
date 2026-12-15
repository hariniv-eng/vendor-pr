"""Vendor PR app — FastAPI backend. Run:  uvicorn backend.main:app --reload"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import config, ifsc
from backend import settings as app_settings
from backend.fields import FIELDS, SECTIONS, UPLOADS
from backend.files import BadFile, sniff
from backend.ocr import engine
from backend.ocr.parsers import PARSERS, UnmaskedAadhaarError
from backend.repo import NotConfigured, get_repo
from backend.service import build_submission
from backend.validators import is_ifsc

log = logging.getLogger("pr-app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # load OCR models in the background so the first upload is fast
    threading.Thread(target=engine.warm_up, daemon=True).start()
    yield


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
    return {"ok": True, **result}


app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
