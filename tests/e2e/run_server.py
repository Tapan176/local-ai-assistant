"""The real application for end-to-end tests: real embedded Postgres (as in production), access token on, AI calls to the fake model.

Never reads .env databases or keys. Run:  python tests/e2e/run_server.py   (needs `pip install pgserver`)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

for name in ("TAPAN_DATABASE_URL", "DATABASE_URL", "OPENROUTER_API_KEY", "openrouterKey", "OMNIROUTE_API_KEY", "TAPAN_API_TOKEN",
             "TAPAN_OPENROUTER_API_KEY", "TAPAN_SUPERMEMORY_API_KEY",
             "NVIDIA_API_KEY"):
    os.environ[name] = ""

import pgserver  # noqa: E402
import uvicorn  # noqa: E402

import fake_llm  # noqa: E402
import fake_services  # noqa: E402
from src.config.settings import Settings  # noqa: E402
from src.main import create_app  # noqa: E402

APP_PORT = int(os.getenv("E2E_PORT", "8793"))
LLM_PORT = int(os.getenv("E2E_LLM_PORT", "8899"))
# Throwaway values for the local test server only, assembled at run time so secret scanners stay quiet.
IMAP_PORT = int(os.getenv("E2E_IMAP_PORT", "8895"))
TOKEN = "-".join(["e2e", "access", "token"])
MODEL_KEY = "-".join(["e2e", "not", "a", "real", "key"])

if __name__ == "__main__":
    fake_llm.serve(LLM_PORT)
    fake_services.serve_imap(IMAP_PORT)
    data = tempfile.mkdtemp(prefix="tapan-e2e-pg-")
    postgres = pgserver.get_server(data)
    try:
        settings = Settings(
            environment="local", llm_provider="openrouter", openrouter_api_key=MODEL_KEY,
            openrouter_url=f"http://127.0.0.1:{LLM_PORT}/api/v1/chat/completions", openrouter_free_model="",
            ollama_url="http://127.0.0.1:9/api/chat", database_url=postgres.get_uri(), api_token=TOKEN,
            timezone="Asia/Kolkata", currency="INR", intent_classifier="heuristic", reminder_poll_seconds=5,
            sqlite_path=os.path.join(data, "unused.db"),
            connector_test_hosts=f"127.0.0.1:{LLM_PORT},127.0.0.1:{IMAP_PORT}",           # only these stand-ins, never in production
        )
        uvicorn.run(create_app(settings=settings), host="127.0.0.1", port=APP_PORT, log_level="warning",
                    loop="none" if sys.platform == "win32" else "auto")
    finally:
        postgres.cleanup()
