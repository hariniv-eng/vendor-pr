"""Email: send messages and read replies from one Microsoft 365 mailbox.

MAIL_PROVIDER=graph  -> Microsoft Graph (app registration in Azure; see README "Email setup").
MAIL_PROVIDER=log    -> nothing is sent; each email is written to the app log and kept in
                        memory (the approvals page shows them). Used until Graph is set up.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend import config

log = logging.getLogger("pr-app.mail")


class MailError(RuntimeError):
    pass


@dataclass
class Reply:
    id: str
    sender: str
    subject: str
    received: str  # ISO 8601, UTC
    text: str      # only the new part of the reply (quoted original removed where possible)


@dataclass
class LogMailer:
    """Development mode: keeps the emails instead of sending them."""
    outbox: list = field(default_factory=list)
    inbox: list = field(default_factory=list)  # tests / the "simulate reply" button put Reply objects here
    name = "log"

    def send(self, to: str, subject: str, html: str) -> None:
        self.outbox.append({"to": to, "subject": subject, "html": html,
                            "at": datetime.now(timezone.utc).isoformat()})
        del self.outbox[:-50]
        log.info("EMAIL (not sent, MAIL_PROVIDER=log) to=%s subject=%s", to, subject)

    def fetch_replies(self, since: str | None) -> list[Reply]:
        new = [r for r in self.inbox if not since or r.received > since]
        self.inbox.clear()
        return new


class GraphMailer:
    """Microsoft Graph with an app registration (client credentials).
    Needs application permissions Mail.Send and Mail.Read, admin-consented."""
    name = "graph"
    GRAPH = "https://graph.microsoft.com/v1.0"

    def __init__(self, tenant: str, client_id: str, secret: str, mailbox: str):
        import httpx
        if not all((tenant, client_id, secret, mailbox)):
            raise MailError("Microsoft Graph is not fully configured: set MS_TENANT_ID, MS_CLIENT_ID, "
                            "MS_CLIENT_SECRET and MAIL_FROM")
        self.tenant, self.client_id, self.secret, self.mailbox = tenant, client_id, secret, mailbox
        self.http = httpx.Client(timeout=20)
        self._token, self._expires = None, 0.0
        self._lock = threading.Lock()

    def _auth(self) -> dict:
        with self._lock:
            if not self._token or time.time() > self._expires - 60:
                r = self.http.post(f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token", data={
                    "grant_type": "client_credentials", "client_id": self.client_id,
                    "client_secret": self.secret, "scope": "https://graph.microsoft.com/.default"})
                if r.status_code != 200:
                    raise MailError(f"Microsoft sign-in failed ({r.status_code}): {r.text[:300]}")
                body = r.json()
                self._token, self._expires = body["access_token"], time.time() + int(body.get("expires_in", 3600))
            return {"Authorization": f"Bearer {self._token}"}

    def send(self, to: str, subject: str, html: str) -> None:
        msg = {"message": {"subject": subject, "body": {"contentType": "HTML", "content": html},
                           "toRecipients": [{"emailAddress": {"address": a.strip()}} for a in to.split(",") if a.strip()]},
               "saveToSentItems": True}
        r = self.http.post(f"{self.GRAPH}/users/{self.mailbox}/sendMail", json=msg, headers=self._auth())
        if r.status_code != 202:
            raise MailError(f"Sending failed ({r.status_code}): {r.text[:300]}")

    def fetch_replies(self, since: str | None) -> list[Reply]:
        since = since or datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        params = {"$filter": f"receivedDateTime gt {since.replace('+00:00', 'Z')}",
                  "$orderby": "receivedDateTime asc", "$top": "50",
                  "$select": "id,subject,from,receivedDateTime,uniqueBody,bodyPreview"}
        headers = {**self._auth(), "Prefer": 'outlook.body-content-type="text"'}
        r = self.http.get(f"{self.GRAPH}/users/{self.mailbox}/mailFolders/inbox/messages", params=params, headers=headers)
        if r.status_code != 200:
            raise MailError(f"Reading the mailbox failed ({r.status_code}): {r.text[:300]}")
        out = []
        for m in r.json().get("value", []):
            sender = ((m.get("from") or {}).get("emailAddress") or {}).get("address", "")
            text = ((m.get("uniqueBody") or {}).get("content") or m.get("bodyPreview") or "")
            received = m["receivedDateTime"].replace("Z", "+00:00")
            out.append(Reply(m["id"], sender, m.get("subject", ""), received, text))
        return out


_mailer = None
_mlock = threading.Lock()


def get_mailer():
    global _mailer
    with _mlock:
        if _mailer is None:
            if config.MAIL_PROVIDER == "graph":
                _mailer = GraphMailer(config.MS_TENANT_ID, config.MS_CLIENT_ID, config.MS_CLIENT_SECRET, config.MAIL_FROM)
            else:
                _mailer = LogMailer()
        return _mailer
