"""
Crawler + indexer.

Pipeline:
  meetings page -> find PDF links -> download unseen PDFs -> extract text
  -> split into chunks attributed to speakers (heuristic) -> index into FTS5.
"""
import hashlib
import logging
import re
from datetime import datetime

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from .config import MEETINGS_PAGE_URL, PDF_DIR, HTTP_TIMEOUT, USER_AGENT
from .db import get_db, init_db

log = logging.getLogger(__name__)

MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        ["January", "February", "March", "April", "May", "June",
         "July", "August", "September", "October", "November", "December"], start=1)
}

# Date like "3 November 2026" appearing in the link text
DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})")

# Speaker markers as used in council minutes, e.g.:
#   "The LORD MAYOR (Cr Adrian Schrinner): ..."
#   "Cr Steve Griffiths: ..."   /   "Ms Jane Doe: ..."
SPEAKER_RE = re.compile(
    r"(?:^|(?<=[.!?\n]))[ \t]*"
    r"(?:"
    r"(?:The\s+)?(?:Right\s+Honourable\s*,?\s*)?(?:the\s+)?LORD\s+MAYOR"
    r"|(?:The\s+)?(?:DEPUTY\s+MAYOR|Deputy\s+Mayor)"
    r"|(?:The\s+)?CHAIRPERSON"
    r"|Chair(?:person|man)?"
    r"|(?:Cr\.?|Councillor)\s+(?:[A-Z][a-zA-Z'\-]+\s+){0,3}[A-Z][A-Z'\-]+"
    r"|(?:Mr|Ms|Mrs|Dr)\.?\s+(?:[A-Z][a-zA-Z'\-]+\s+){0,3}[A-Z][A-Z'\-]+"
    r")"
    r"(?:\s*\(([^)]{0,120})\))?"
    r"\s*[:\u2014]",
    re.MULTILINE,
)

CHUNK_WORDS = 220  # approximate words per chunk for unattributed text


def classify_link(href: str, text: str):
    """Return (meeting_type, is_minutes) inferred from link text/URL."""
    t = text.lower() + " " + href.lower()
    if "council minutes" in t or ("minutes" in t and "council" in t):
        return "Council", True
    if "minutes" in t:
        return "Committee", True
    return None, False


def parse_date(text: str):
    m = DATE_RE.search(text)
    if not m:
        return None
    day, month, year = m.groups()
    month_num = MONTHS.get(month.lower())
    if not month_num:
        return None
    try:
        return datetime(int(year), month_num, int(day)).strftime("%Y-%m-%d")
    except ValueError:
        return None


def find_pdfs(html: str, base_url: str):
    """Yield dicts {url, title, meeting_date, meeting_type}."""
    soup = BeautifulSoup(html, "html.parser")
    seen = set()
    for a in soup.find_all("a", href=True):
        href, text = a["href"], a.get_text(" ", strip=True)
        if ".pdf" not in href.lower():
            continue
        url = httpx.URL(base_url).join(href)
        u = str(url)
        if u in seen:
            continue
        seen.add(u)
        meeting_type, is_minutes = classify_link(u, text)
        if not is_minutes:
            continue
        yield {
            "url": u,
            "title": text or u.rsplit("/", 1)[-1],
            "meeting_date": parse_date(text),
            "meeting_type": meeting_type or "Unknown",
        }


def extract_pages(pdf_bytes: bytes):
    """Yield (page_number, text)."""
    import io
    reader = PdfReader(io.BytesIO(pdf_bytes))
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:
            log.warning("Could not extract page %d", i, exc_info=True)
            text = ""
        if text.strip():
            yield i, text


def _word_chunks(text: str, words=CHUNK_WORDS):
    tokens = text.split()
    for i in range(0, len(tokens), words):
        yield " ".join(tokens[i: i + words])


def chunk_by_speaker(page_text: str):
    """
    Split a page's text into utterances where a speaker marker is detected.
    Heuristic fallback: fixed-size word chunks labelled 'Unattributed'.
    Returns list of (speaker, text).
    """
    matches = list(SPEAKER_RE.finditer(page_text))
    chunks = []
    if matches:
        head = page_text[: matches[0].start()].strip()
        for piece in _word_chunks(head):
            chunks.append(("Unattributed", piece))
        for i, m in enumerate(matches):
            raw = (m.group(1) or m.group(0)).rstrip(":\u2014 \n")
            name = " ".join(raw.split())
            if name.lower().startswith("the "):
                name = name[4:].strip()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(page_text)
            body = page_text[m.end(): end].strip()
            chunks.append((name, body))
    else:
        chunks.extend(("Unattributed", c) for c in _word_chunks(page_text))
    return [(s, t) for s, t in chunks if t.strip()]


def index_document(db, meta: dict, pdf_bytes: bytes) -> int:
    """Insert document + chunk rows. Triggers populate the FTS index."""
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    fname = hashlib.sha1(meta["url"].encode()).hexdigest()[:16] + ".pdf"
    path = PDF_DIR / fname
    path.write_bytes(pdf_bytes)

    cur = db.execute(
        "INSERT INTO documents (url, title, meeting_date, meeting_type, pdf_path) "
        "VALUES (?, ?, ?, ?, ?)",
        (meta["url"], meta["title"], meta["meeting_date"],
         meta["meeting_type"], str(path)),
    )
    doc_id = cur.lastrowid

    count = 0
    for page_no, page_text in extract_pages(pdf_bytes):
        for speaker, body in chunk_by_speaker(page_text):
            db.execute(
                "INSERT INTO chunks (doc_id, page_no, speaker, text) "
                "VALUES (?, ?, ?, ?)",
                (doc_id, page_no, speaker, body),
            )
            count += 1
    log.info("Indexed '%s': %d chunks", meta["title"], count)
    return doc_id


def run_scrape(full_refresh: bool = False) -> dict:
    """Main entry: fetch page, download new PDFs, index them."""
    init_db()
    stats = {"found": 0, "indexed": 0, "skipped": 0, "errors": 0}
    with httpx.Client() as client:
        r = client.get(MEETINGS_PAGE_URL, headers={"User-Agent": USER_AGENT},
                       follow_redirects=True, timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        docs = list(find_pdfs(r.text, MEETINGS_PAGE_URL))

        with get_db() as db:
            if full_refresh:
                db.execute("DELETE FROM documents")  # cascades to chunks; triggers clean FTS
            known = {row["url"] for row in db.execute("SELECT url FROM documents")}

        stats["found"] = len(docs)
        for meta in docs:
            if meta["url"] in known:
                stats["skipped"] += 1
                continue
            try:
                pdf_bytes = _download(client, meta["url"])
                with get_db() as db:
                    index_document(db, meta, pdf_bytes)
                stats["indexed"] += 1
            except Exception:
                log.exception("Failed to index %s", meta["url"])
                stats["errors"] += 1
    return stats


def _download(client: httpx.Client, url: str) -> bytes:
    r = client.get(url, headers={"User-Agent": USER_AGENT},
                   follow_redirects=True, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.content
