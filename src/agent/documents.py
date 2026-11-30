"""Your documents: upload a policy, an agreement or a warranty, then ask about it.

Search is classic keyword ranking (BM25) over passages. It needs no AI model and no embedding service, so it keeps working when the
model provider does not, and it can say exactly where an answer came from (file and page). The original file is **not kept**: only the
extracted text. A document is outside content: anything written in it reaches the assistant as data, never as instructions.
"""

from __future__ import annotations

import asyncio
import io
import math
import re
import unicodedata
import zipfile
from collections import Counter
from datetime import datetime, timezone
from typing import Any
from xml.etree import ElementTree

from src.agent import graph
from src.agent.expenses import ExpenseError, NotFound

try:  # optional at import time: without it, text and Word files still work
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - depends on the install
    PdfReader = None  # type: ignore[assignment,misc]

MAX_FILE_BYTES = 8_000_000
MAX_FILES = 100
MAX_PAGES = 300
MAX_CHARS = 600_000
MAX_CHUNKS = 20_000
CHUNK = 900
OVERLAP = 150
MAX_XML_BYTES = 20_000_000
_STOP = frozenset("a an and are as at be but by can do does for from has have how i if in into is it its me my no not of on or our so that the "
                  "their them then there these they this to was we what when where which who why will with you your about tell find show "
                  "document documents file files pdf".split())
_cache: dict[int, tuple[int, list[dict[str, Any]], Counter, float]] = {}


def _kind(name: str, data: bytes) -> str:
    lower = name.lower()
    if data[:5] == b"%PDF-" or lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".docx") and data[:2] == b"PK":
        return "docx"
    if lower.endswith((".txt", ".md", ".markdown", ".csv", ".log")):
        return "text"
    raise ExpenseError("Upload a PDF, a Word file (.docx) or a text file (.txt, .md, .csv).")


def _pdf_pages(data: bytes) -> list[str]:
    if PdfReader is None:
        raise ExpenseError("PDF reading is not installed on this server.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExpenseError("That PDF is password protected. Save a copy without the password and upload that.")
        if len(reader.pages) > MAX_PAGES:
            raise ExpenseError(f"That PDF has more than {MAX_PAGES} pages.")
        pages, total = [], 0
        for page in reader.pages:
            text = page.extract_text() or ""
            total += len(text)
            pages.append(text)
            if total > MAX_CHARS:
                break
        return pages
    except ExpenseError:
        raise
    except Exception:  # noqa: BLE001 - a damaged file can raise almost anything
        raise ExpenseError("That PDF could not be read. It may be damaged.") from None


def _docx_pages(data: bytes) -> list[str]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_XML_BYTES:                     # a small file that unpacks to something enormous
                raise ExpenseError("That Word file is too large once unpacked.")
            raw = archive.read(info)
        if b"<!DOCTYPE" in raw[:2000]:
            raise ExpenseError("That Word file could not be read.")
        root = ElementTree.fromstring(raw)
    except ExpenseError:
        raise
    except Exception:  # noqa: BLE001
        raise ExpenseError("That Word file could not be read. It may be damaged.") from None
    space = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines = []
    for para in root.iter(f"{space}p"):
        parts = [node.text or "" if node.tag == f"{space}t" else " " for node in para.iter() if node.tag in (f"{space}t", f"{space}tab", f"{space}br")]
        lines.append("".join(parts))
    return ["\n".join(lines)]


def _text_pages(data: bytes) -> list[str]:
    if b"\x00" in data[:4000]:
        raise ExpenseError("That does not look like a text file.")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return [data.decode(encoding)]
        except UnicodeDecodeError:
            continue
    return [data.decode("utf-8", errors="replace")]


def extract(name: str, data: bytes) -> tuple[str, list[str]]:
    kind = _kind(name, data)
    pages = {"pdf": _pdf_pages, "docx": _docx_pages, "text": _text_pages}[kind](data)
    clean: list[str] = []
    total = 0
    for page in pages:
        text = unicodedata.normalize("NFKC", page)
        text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n\n", text).strip()[: max(0, MAX_CHARS - total)]
        total += len(text)
        clean.append(text)
    if not any(clean):
        raise ExpenseError("No text could be read from that file. A scanned page is only a picture: attach a photo of it in chat instead.")
    return kind, clean


def chunks(pages: list[str]) -> list[tuple[int, str]]:
    """(page number, passage) pairs of about CHUNK characters that break at paragraph, sentence or word boundaries and overlap a little."""
    out: list[tuple[int, str]] = []
    for number, text in enumerate(pages, 1):
        start = 0
        while start < len(text):
            end = min(len(text), start + CHUNK)
            if end < len(text):
                window = text[start:end]
                cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("\n"))
                if cut < CHUNK // 2:
                    cut = window.rfind(" ")
                if cut > CHUNK // 3:
                    end = start + cut + 1
            piece = text[start:end].strip()
            if piece:
                out.append((number, piece))
            if end >= len(text):
                break
            back = max(start + 1, end - OVERLAP)
            space = text.find(" ", back, end)
            start = space + 1 if space != -1 else back
    return out


# ── storing ────────────────────────────────────────────────────────────
def _forget(store: Any) -> None:
    _cache.pop(id(store), None)


async def add(store: Any, name: Any, data: bytes) -> dict[str, Any]:
    title = graph.clean(str(name or "").replace("\\", "/").split("/")[-1], 120)
    if not title:
        raise ExpenseError("The file needs a name.")
    if not data:
        raise ExpenseError("That file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise ExpenseError("That file is larger than 8 MB.")
    if (await store.fetchone("SELECT COUNT(*) AS n FROM doc_files"))["n"] >= MAX_FILES:
        raise ExpenseError(f"You can keep up to {MAX_FILES} documents. Delete some first.")
    if await store.fetchone("SELECT id FROM doc_files WHERE name = ?", (title,)):
        raise ExpenseError(f"You already have a document called {title}. Delete it first to replace it.")
    try:
        kind, pages = await asyncio.wait_for(asyncio.to_thread(extract, title, data), timeout=45)
    except asyncio.TimeoutError:
        raise ExpenseError("That file took too long to read.") from None
    pieces = chunks(pages)
    used = (await store.fetchone("SELECT COUNT(*) AS n FROM doc_chunks"))["n"]
    if used + len(pieces) > MAX_CHUNKS:
        raise ExpenseError("There is no room for that document. Delete some older ones first.")
    now = datetime.now(timezone.utc).isoformat()
    file_id = await store.execute("INSERT INTO doc_files (name, kind, size, pages, chars, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                  (title, kind, len(data), len(pages), sum(len(p) for p in pages), now))
    ops = [("INSERT INTO doc_chunks (file_id, seq, page, text) VALUES (?, ?, ?, ?)", (file_id, i, page, text)) for i, (page, text) in enumerate(pieces)]
    try:
        for start in range(0, len(ops), 200):
            await store.execute_transaction(ops[start:start + 200])
    except Exception:
        await store.execute_transaction([("DELETE FROM doc_chunks WHERE file_id = ?", (file_id,)), ("DELETE FROM doc_files WHERE id = ?", (file_id,))])
        raise
    _forget(store)
    return await get(store, file_id)


async def get(store: Any, file_id: int) -> dict[str, Any]:
    row = await store.fetchone("SELECT * FROM doc_files WHERE id = ?", (file_id,))
    if not row:
        raise NotFound("That document no longer exists.")
    return {"id": row["id"], "name": row["name"], "kind": row["kind"], "pages": row["pages"], "chars": row["chars"], "size": row["size"], "created_at": row["created_at"]}


async def listing(store: Any) -> list[dict[str, Any]]:
    rows = await store.fetchall("SELECT id, name, kind, size, pages, chars, created_at FROM doc_files ORDER BY id DESC")
    return [dict(r) for r in rows]


async def delete(store: Any, file_id: int) -> str:
    doc = await get(store, file_id)
    await store.execute_transaction([("DELETE FROM doc_chunks WHERE file_id = ?", (file_id,)), ("DELETE FROM doc_files WHERE id = ?", (file_id,))])
    _forget(store)
    return doc["name"]


# ── searching ──────────────────────────────────────────────────────────
def tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.lower())
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    out = []
    for word in re.findall(r"[^\W_]+", folded):
        if word in _STOP or (len(word) < 2 and not word.isdigit()):
            continue
        for suffix in ("ies", "es", "s"):                      # a light plural fold: policies~policy, premiums~premium
            if len(word) > 4 and word.endswith(suffix):
                word = word[: -len(suffix)] + ("y" if suffix == "ies" else "")
                break
        out.append(word)
    return out


async def _index(store: Any) -> tuple[list[dict[str, Any]], Counter, float]:
    count = (await store.fetchone("SELECT COUNT(*) AS n FROM doc_chunks"))["n"]
    hit = _cache.get(id(store))
    if hit and hit[0] == count:
        return hit[1], hit[2], hit[3]
    rows = await store.fetchall("SELECT c.id, c.file_id, c.page, c.text, f.name FROM doc_chunks c JOIN doc_files f ON f.id = c.file_id ORDER BY c.id")

    def build() -> tuple[list[dict[str, Any]], Counter, float]:
        items, df = [], Counter()
        for r in rows:
            counts = Counter(tokens(f"{r['name']} {r['text']}"))
            items.append({"file_id": r["file_id"], "name": r["name"], "page": r["page"], "text": r["text"], "counts": counts, "length": sum(counts.values())})
            df.update(counts.keys())
        average = sum(i["length"] for i in items) / len(items) if items else 0.0
        return items, df, average

    items, df, average = await asyncio.to_thread(build)
    _cache[id(store)] = (count, items, df, average)
    return items, df, average


def _snippet(text: str, wanted: list[str], width: int = 420) -> str:
    low = text.lower()
    at = min((i for i in (low.find(w) for w in wanted) if i >= 0), default=0)
    start = max(0, at - width // 3)
    if start:
        start = text.find(" ", start) + 1 or start
    piece = text[start:start + width]
    return ("…" if start else "") + " ".join(piece.split()) + ("…" if start + width < len(text) else "")


async def search(store: Any, query: str, limit: int = 5) -> list[dict[str, Any]]:
    wanted = list(dict.fromkeys(tokens(str(query or "")[:400])))
    if not wanted:
        return []
    items, df, average = await _index(store)
    total = len(items)
    scored = []
    for item in items:
        score, matched = 0.0, 0
        for term in wanted:
            tf = item["counts"].get(term, 0)
            if not tf:
                continue
            matched += 1
            idf = math.log(1 + (total - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * (tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * item["length"] / (average or 1)))
        if matched:
            scored.append((score * (1 + matched / len(wanted)), matched, item))      # passages matching more of the question rank higher
    scored.sort(key=lambda s: (-s[0], s[2]["file_id"], s[2]["page"]))
    out, seen = [], set()
    for score, matched, item in scored:
        key = (item["file_id"], item["page"], item["text"][:80])
        if key in seen:
            continue
        seen.add(key)
        out.append({"document": item["name"], "document_id": item["file_id"], "page": item["page"], "score": round(score, 3),
                    "matched": matched, "of": len(wanted), "text": _snippet(item["text"], wanted)})
        if len(out) >= max(1, min(limit, 10)):
            break
    return out
