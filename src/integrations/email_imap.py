"""Email connector (read only) over IMAP with an app password.

For Gmail: turn on 2-step verification, create an "app password", and paste it with your address. The connector only ever opens the
inbox read-only and uses PEEK, so nothing is marked read, moved, sent or deleted. Only a short list of well-known providers is allowed
(so this can never be pointed at an internal server). The password is stored server side, never returned to the browser and never
exported. Message text is untrusted: it reaches the assistant as data, and a turn that has read email cannot delete or change things
or open web addresses (see the safety rule in the agent loop).
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.utils import formatdate, make_msgid
from html import unescape
from typing import Any, Callable

from src.agent import graph
from src.agent.expenses import ExpenseError
from src.integrations import testhosts

KEY = "email_account"
HOSTS = {"imap.gmail.com": "Gmail", "outlook.office365.com": "Outlook", "imap.mail.yahoo.com": "Yahoo"}
MAX_MESSAGES = 15
SNIPPET = 300
FETCH_BYTES = 30_000
TIMEOUT = 20
_ADDRESS = re.compile(r"^[^@\s\"]{1,64}@[^@\s\"]{1,190}\.[A-Za-z]{2,24}$")


def _connect(host: str) -> imaplib.IMAP4:
    if testhosts.is_test_host(host):                                  # a stand-in server for tests; never allowed in production
        name, port = host.rsplit(":", 1)
        return imaplib.IMAP4(name, int(port), timeout=TIMEOUT)
    return imaplib.IMAP4_SSL(host, 993, timeout=TIMEOUT)


def _known(host: str) -> bool:
    return host in HOSTS or testhosts.is_test_host(host)


async def account(store: Any) -> dict[str, str] | None:
    row = await store.fetchone("SELECT value FROM app_settings WHERE id = ?", (KEY,))
    try:
        data = json.loads(row["value"]) if row else None
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("password") and _known(str(data.get("host"))) else None


async def status(store: Any) -> dict[str, Any]:
    acc = await account(store)
    return {"connected": bool(acc), "address": acc["address"] if acc else "", "provider": HOSTS.get(acc["host"], "Test server") if acc else "", "providers": HOSTS}


def _login(host: str, address: str, password: str, connect: Callable[[str], Any]) -> Any:
    try:
        box = connect(host)
    except (OSError, imaplib.IMAP4.error):
        raise ExpenseError("The mail server could not be reached right now.") from None
    try:
        box.login(address, password)
    except imaplib.IMAP4.error:
        _close(box)
        raise ExpenseError("The mail server refused the sign-in. For Gmail use a 16-character app password (not your normal password) with 2-step verification on.") from None
    return box


def _close(box: Any) -> None:
    try:
        box.logout()
    except Exception:  # noqa: BLE001 - closing is best effort
        pass


async def connect_account(store: Any, address: Any, password: Any, host: Any = "imap.gmail.com", connect: Callable[[str], Any] = _connect) -> dict[str, Any]:
    addr = str(address or "").strip()
    secret = re.sub(r"\s+", "", str(password or ""))
    server = str(host or "imap.gmail.com").strip().lower()
    if not _known(server):
        raise ExpenseError("Choose one of the supported providers: " + ", ".join(HOSTS.values()) + ".")
    if not _ADDRESS.match(addr):
        raise ExpenseError("That does not look like an email address.")
    if not 8 <= len(secret) <= 200:
        raise ExpenseError("Paste the app password (for Gmail it is 16 letters).")

    def check() -> None:
        box = _login(server, addr, secret, connect)
        _close(box)

    await asyncio.to_thread(check)
    await store.execute(
        "INSERT INTO app_settings (id, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (KEY, json.dumps({"address": addr, "password": secret, "host": server}), datetime.now(timezone.utc).isoformat()),
    )
    return await status(store)


async def disconnect(store: Any) -> None:
    await store.execute("DELETE FROM app_settings WHERE id = ?", (KEY,))


def _header(message: Message, name: str) -> str:
    try:
        return graph.clean(str(make_header(decode_header(message.get(name, "")))), 200)
    except Exception:  # noqa: BLE001 - a malformed header must not lose the message
        return graph.clean(message.get(name, ""), 200)


def _body_text(message: Message) -> str:
    plain, html = "", ""
    for part in message.walk() if message.is_multipart() else [message]:
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html") or str(part.get("Content-Disposition", "")).startswith("attachment"):
            continue
        payload = part.get_payload(decode=True) or b""
        try:
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        if kind == "text/plain" and not plain:
            plain = text
        elif kind == "text/html" and not html:
            html = text
    if not plain and html:
        plain = unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", html)))
    plain = re.sub(r"https?://\S+", "[link]", plain)                  # links are noise and the usual carrier of tracking and lures
    return graph.clean(plain, SNIPPET)


def _read(acc: dict[str, str], unread_only: bool, days: int, query: str, limit: int, connect: Callable[[str], Any]) -> list[dict[str, Any]]:
    box = _login(acc["host"], acc["address"], acc["password"], connect)
    try:
        box.select("INBOX", readonly=True)
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
        criteria = ["SINCE", since] + (["UNSEEN"] if unread_only else [])
        kind, data = box.search(None, *criteria)
        if kind != "OK":
            raise ExpenseError("The mail search failed.")
        ids = data[0].split()[-(100 if query else limit):]
        out: list[dict[str, Any]] = []
        needle = query.casefold()
        for msg_id in reversed(ids):
            kind, parts = box.fetch(msg_id, f"(BODY.PEEK[]<0.{FETCH_BYTES}>)")
            if kind != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            message = email.message_from_bytes(parts[0][1])
            item = {"from": _header(message, "From"), "subject": _header(message, "Subject") or "(no subject)", "date": _header(message, "Date"), "preview": _body_text(message)}
            if needle and needle not in f"{item['from']} {item['subject']} {item['preview']}".casefold():
                continue
            out.append(item)
            if len(out) >= limit:
                break
        return out
    finally:
        _close(box)


async def read_messages(store: Any, unread_only: Any = True, days: Any = 3, query: Any = "", limit: Any = 8, connect: Callable[[str], Any] = _connect) -> dict[str, Any]:
    acc = await account(store)
    if acc is None:
        return {"connected": False, "messages": []}
    try:
        span, count = max(1, min(int(days or 3), 30)), max(1, min(int(limit or 8), MAX_MESSAGES))
    except (TypeError, ValueError):
        raise ExpenseError("Days and limit must be whole numbers.") from None
    unread = str(unread_only).strip().lower() not in ("false", "0", "no")
    try:
        found = await asyncio.wait_for(asyncio.to_thread(_read, acc, unread, span, str(query or "").strip()[:100], count, connect), timeout=28)
    except asyncio.TimeoutError:
        raise ExpenseError("The mail server is too slow right now.") from None
    except (OSError, imaplib.IMAP4.error):
        raise ExpenseError("Reading the mailbox failed. Try again in a moment.") from None
    return {"connected": True, "unread_only": unread, "days": span, "messages": found}


# ── drafts (the only thing ever written to a mailbox; there is no way to send) ─
_LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$')


def _drafts_folder(box: Any) -> str:
    kind, lines = box.list()
    if kind != "OK":
        raise ExpenseError("The mailbox did not list its folders.")
    names: list[str] = []
    for line in lines or []:
        match = _LIST_LINE.match(line if isinstance(line, bytes) else str(line).encode())
        if not match:
            continue
        name = match.group("name").strip().strip(b'"').decode("utf-8", "replace")
        if b"\\drafts" in match.group("flags").lower():
            return name
        names.append(name)
    for wanted in ("[Gmail]/Drafts", "Drafts", "Draft", "INBOX.Drafts"):
        if wanted in names:
            return wanted
    raise ExpenseError("I could not find a Drafts folder in that mailbox.")


async def save_draft(store: Any, to: list[str], subject: str, body: str, settings: Any = None, connect: Callable[[str], Any] | None = None) -> str:
    """Put a message in the Drafts folder. Returns the folder's name. Nothing is sent."""
    acc = await account(store)
    if acc is None:
        raise ExpenseError("No email is connected. Add it in Settings, Connections.")

    def work() -> str:
        box = _login(acc["host"], acc["address"], acc["password"], connect or _connect)
        try:
            folder = _drafts_folder(box)
            message = EmailMessage()
            message["From"] = acc["address"]
            message["To"] = ", ".join(to)
            message["Subject"] = subject
            message["Date"] = formatdate(localtime=True)
            message["Message-ID"] = make_msgid(domain="assistant.local")
            message.set_content(body)
            quoted = '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'
            kind, _ = box.append(quoted, "(\\Draft)", imaplib.Time2Internaldate(time.time()), message.as_bytes())
            if kind != "OK":
                raise ExpenseError("The mailbox refused to save the draft.")
            return folder
        finally:
            _close(box)

    try:
        return await asyncio.wait_for(asyncio.to_thread(work), timeout=28)
    except asyncio.TimeoutError:
        raise ExpenseError("The mail server is too slow right now.") from None
    except (OSError, imaplib.IMAP4.error):
        raise ExpenseError("Saving the draft failed. Try again in a moment.") from None
