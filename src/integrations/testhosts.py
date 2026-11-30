"""Local stand-in servers for end-to-end tests (mail, calendar, plug-ins).

The connectors normally refuse anything that is not https to a public server (or, for mail, a known provider). Tests need to point them
at fake servers on this machine, so exact ``host:port`` pairs can be allowed. This is **ignored in production**, whatever the setting says.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

ALLOWED: set[str] = set()


def configure(settings: Any) -> None:
    ALLOWED.clear()
    if str(getattr(settings, "environment", "")).lower() in ("prod", "production"):
        return
    ALLOWED.update(h.strip().lower() for h in str(getattr(settings, "connector_test_hosts", "") or "").split(",") if h.strip())


def is_test_url(url: str) -> bool:
    return urlparse(url).netloc.lower() in ALLOWED


def is_test_host(host: str) -> bool:
    return str(host).strip().lower() in ALLOWED
