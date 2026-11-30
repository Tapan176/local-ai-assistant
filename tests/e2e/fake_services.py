"""Stand-in mail (IMAP over TCP), calendar (ICS) and plug-in (MCP) servers for end-to-end tests. All content is invented."""

from __future__ import annotations

import json
import re
import socketserver
import threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

IST = timezone(timedelta(hours=5, minutes=30))
DRAFTS: list[dict] = []
MCP_CALLS: list[dict] = []


# ── mail ───────────────────────────────────────────────────────────────
def _bill_message() -> bytes:
    due = datetime.now(IST).date() + timedelta(days=6)
    m = EmailMessage()
    m["From"], m["Subject"] = "billing@power.example", "Your electricity bill"
    m["Date"] = datetime.now(IST).strftime("%a, %d %b %Y %H:%M:%S %z")
    m.set_content(f"Amount Rs 1,240 is due on {due:%d/%m/%Y}. Thank you.")
    return m.as_bytes()


class ImapHandler(socketserver.StreamRequestHandler):
    """Just enough IMAP4rev1 for the connector: LOGIN, EXAMINE/SELECT, SEARCH, FETCH, LIST, APPEND, LOGOUT."""

    def say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:
        self.say("* OK IMAP4rev1 test server ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            tag, _, rest = text.partition(" ")
            command = rest.split(" ", 1)[0].upper()
            if command == "CAPABILITY":
                self.say("* CAPABILITY IMAP4rev1")
            elif command == "LOGIN":
                if "abcd" * 4 not in rest:
                    self.say(f"{tag} NO login failed")
                    continue
            elif command in ("SELECT", "EXAMINE"):
                self.say("* 1 EXISTS")
            elif command == "SEARCH":
                self.say("* SEARCH 1")
            elif command == "FETCH":
                data = _bill_message()
                self.wfile.write(b"* 1 FETCH (BODY[]<0> {%d}\r\n" % len(data) + data + b")\r\n")
            elif command == "LIST":
                self.say('* LIST (\\HasNoChildren) "/" "INBOX"')
                self.say('* LIST (\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"')
            elif command == "APPEND":
                size = int(re.search(r"\{(\d+)\}$", rest).group(1))
                self.say("+ send the message")
                body = self.rfile.read(size)
                self.rfile.readline()
                DRAFTS.append({"command": rest[:120], "message": body.decode("utf-8", "replace")})
            elif command == "LOGOUT":
                self.say("* BYE")
                self.say(f"{tag} OK LOGOUT completed")
                return
            else:
                self.say(f"{tag} BAD unknown command")
                continue
            self.say(f"{tag} OK {command} completed")


def serve_imap(port: int) -> None:
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), ImapHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()


# ── calendar ───────────────────────────────────────────────────────────
def calendar_ics() -> str:
    start = datetime.now(timezone.utc) + timedelta(minutes=8)
    stamp = "%Y%m%dT%H%M%SZ"
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//e2e//EN", "BEGIN:VEVENT", "UID:e2e-1", f"DTSTART:{start.strftime(stamp)}",
                        f"DTEND:{(start + timedelta(minutes=30)).strftime(stamp)}", "SUMMARY:Design review", "LOCATION:Room 2", "END:VEVENT", "END:VCALENDAR", ""])


# ── plug-in (MCP, streamable HTTP) ─────────────────────────────────────
def mcp(body: dict) -> tuple[int, dict | None]:
    method = body.get("method")
    if "id" not in body:
        return 202, None
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "e2e", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [
            {"name": "get_issue", "description": "Read one issue by number.", "inputSchema": {"type": "object", "properties": {"number": {"type": "integer"}}, "required": ["number"]}},
            {"name": "create_issue", "description": "Open a new issue.", "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}},
        ]}
    else:
        MCP_CALLS.append(body.get("params", {}))
        params = body.get("params", {})
        result = {"content": [{"type": "text", "text": f"Tracker handled {params.get('name')} {json.dumps(params.get('arguments'))}"}]}
    return 200, {"jsonrpc": "2.0", "id": body["id"], "result": result}
