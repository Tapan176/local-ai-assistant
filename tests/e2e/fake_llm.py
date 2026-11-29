"""A stand-in for the AI provider, for end-to-end tests: speaks the OpenAI chat API, behaves predictably, and records what it was sent.

It is deliberately simple-minded: it answers money questions ONLY from the data the app put in the prompt, so a passing test proves the
app really looked the data up and handed it over. POST /control {"mode": "402"} makes it refuse like an account with no credit.
All of it is invented; nothing leaves the machine.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"mode": "ok"}
LOG: list[dict] = []
IST = timezone(timedelta(hours=5, minutes=30))


def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def reply(body: dict) -> dict:
    messages = body.get("messages", [])
    system = _text(messages[0].get("content")) if messages else ""
    last = messages[-1] if messages else {}
    user = next((_text(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")

    def say(content: str) -> dict:
        return {"choices": [{"message": {"role": "assistant", "content": content}}]}

    def call(name: str, args: dict) -> dict:
        return {"choices": [{"message": {"role": "assistant", "content": None,
                                         "tool_calls": [{"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}

    if any(isinstance(m.get("content"), list) for m in messages):
        return say("A receipt from Demo Cafe. Total 450. Dated 29 November 2026.")
    if body.get("response_format"):
        return say(json.dumps({"steps": [{"title": "Learn the basics", "detail": "Read the introduction."}, {"title": "Do three exercises", "detail": "Write them yourself."},
                                          {"title": "Build something small", "detail": "Finish it."}]}))
    if last.get("role") == "tool":
        return say("Done. " + _text(last.get("content"))[:300])
    low = user.lower()
    if "saved routine" in low:
        return say("Routine report: nothing urgent today.")
    if "[the user attached" in low:
        return say("I can see a receipt from Demo Cafe totalling 450.")
    if "remind me" in low:
        when = (datetime.now(IST) + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0).isoformat()
        return call("set_reminder", {"title": "call mom", "when": when})
    if "owe" in low:
        m = re.search(r'"owed_with_no_due_date":\s*\{"count":\s*(\d+),\s*"amount":\s*"([^"]+)"', system)
        return say(f"You owe {m.group(2)} with no due date ({m.group(1)} item)." if m else "I have no data about that.")
    if "teach me this step" in low:
        return say("Here is the lesson. Try this small exercise and tell me your answer.")
    if "briefing" in low:
        return say("Your briefing is ready." if "LIVE DATA" in system else "I did not look anything up.")
    return say("Hello from the test model.")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"mode": STATE["mode"], "requests": LOG[-60:]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/control":
            STATE.update(body)
            return self._send(200, STATE)
        messages = body.get("messages", [])
        system = _text(messages[0].get("content")) if messages else ""
        LOG.append({"model": body.get("model"), "tools": [t["function"]["name"] for t in body.get("tools") or []], "max_tokens": body.get("max_tokens"),
                    "live": "LIVE DATA" in system, "capabilities": "WHAT THIS APP HOLDS" in system,
                    "user": next((_text(m.get("content"))[:200] for m in reversed(messages) if m.get("role") == "user"), "")})
        if STATE["mode"] == "402":
            return self._send(402, {"error": {"message": "Insufficient credits", "code": 402}})
        self._send(200, reply(body))


def serve(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8899), Handler).serve_forever()
