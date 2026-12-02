import logging

from apscheduler.schedulers.background import BackgroundScheduler

from .config import SCRAPE_INTERVAL_DAYS
from .scraper import run_scrape

log = logging.getLogger(__name__)


def start_scheduler() -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone="Australia/Brisbane")
    sched.add_job(
        run_scrape,
        trigger="interval",
        days=SCRAPE_INTERVAL_DAYS,
        id="weekly-scrape",
        max_instances=1,
        coalesce=True,
    )
    sched.start()
    log.info("Weekly scrape scheduled every %d days", SCRAPE_INTERVAL_DAYS)
    return sched