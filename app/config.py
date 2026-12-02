import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PDF_DIR = DATA_DIR / "pdfs"
DB_PATH = DATA_DIR / "minutes.db"

MEETINGS_PAGE_URL = (
    "https://www.brisbane.qld.gov.au/about-council/governance-and-strategy/"
    "council-and-standing-committee-meetings"
)

# Weekly check interval in days (7 = every week)
SCRAPE_INTERVAL_DAYS = int(os.environ.get("SCRAPE_INTERVAL_DAYS", "7"))

# Optional shared secret required to trigger a manual re-index via /admin/refresh
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")

# Be a polite crawler: generous timeout, no parallel hammering
HTTP_TIMEOUT = 60
USER_AGENT = "BCC-Minutes-Search/1.0 (public-interest search engine)"