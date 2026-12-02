import logging

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from .config import ADMIN_TOKEN, DATA_DIR
from .db import connect, init_db
from .scheduler import start_scheduler
from .scraper import run_scrape

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="Brisbane City Council Minutes Search")
templates = Jinja2Templates(directory="app/templates")


@app.on_event("startup")
def startup():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    # Index once on boot if the DB is empty, then let the weekly job take over.
    conn = connect()
    try:
        n = conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"]
    finally:
        conn.close()
    if n == 0:
        log.info("Empty database — running initial scrape...")
        run_scrape()
    start_scheduler()


# ------------------------- API -------------------------

@app.get("/api/search")
def api_search(
    q: str = Query("", description="Keyword query"),
    speaker: str = Query("", description="Exact speaker filter"),
    frm: str = Query("", alias="from", description="YYYY-MM-DD"),
    to: str = Query("", description="YYYY-MM-DD"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
):
    where, params = [], []
    if q.strip():
        where.append("chunks_fts MATCH ?")
        params.append(_fts_query(q))
    if speaker.strip():
        where.append("c.speaker = ?")
        params.append(speaker.strip())
    if frm:
        where.append("d.meeting_date >= ?")
        params.append(frm)
    if to:
        where.append("d.meeting_date <= ?")
        params.append(to)
    clause = ("WHERE " + " AND ".join(where)) if where else ""

    conn = connect()
    try:
        total = conn.execute(
            f"""SELECT COUNT(*) AS n
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid
                JOIN documents d ON d.id = c.doc_id
                {clause}""",
            params,
        ).fetchone()["n"]

        offset = (page - 1) * per_page
        rows = conn.execute(
            f"""SELECT
                  snippet(chunks_fts, 0, '<mark>', '</mark>', '…', 24) AS snip,
                  c.speaker, c.page_no,
                  d.title, d.meeting_date, d.meeting_type, d.url
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid
                JOIN documents d ON d.id = c.doc_id
                {clause}
                ORDER BY d.meeting_date DESC
                LIMIT ? OFFSET ?""",
            params + [per_page, offset],
        ).fetchall()

        speakers = [
            r["speaker"] for r in conn.execute(
                "SELECT DISTINCT speaker FROM chunks "
                "WHERE speaker != 'Unattributed' ORDER BY speaker"
            )
        ]
        stats = conn.execute(
            "SELECT (SELECT COUNT(*) FROM documents) AS docs, "
            "(SELECT COUNT(*) FROM chunks) AS chunks"
        ).fetchone()
    finally:
        conn.close()

    return {
        "total": total, "page": page, "per_page": per_page,
        "results": [dict(r) for r in rows],
        "speakers": speakers,
        "stats": dict(stats),
    }


def _fts_query(q: str) -> str:
    """
    Make user queries FTS-friendly:
      * plain words -> prefix search ("metr" matches metro/metropolitan)
      * quoted phrases are preserved
    """
    tokens = q.replace('"', " ").split()
    return " ".join(f'"{t}"*' for t in tokens)


@app.post("/admin/refresh")
def admin_refresh(x_admin_token: str = Header(default="")):
    if ADMIN_TOKEN and x_admin_token != ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="Forbidden")
    return run_scrape()


@app.get("/health")
def health():
    return {"ok": True}

@app.get("/api/speakers")
def api_speakers():
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT speaker, COUNT(*) AS n FROM chunks "
            "WHERE speaker != 'Unattributed' "
            "GROUP BY speaker ORDER BY speaker"
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ------------------------- Frontend -------------------------

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})
