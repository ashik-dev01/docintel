"""RQ worker entry point:  `python -m app.worker`  (one process per container/core)."""

from __future__ import annotations

import logging

from redis import Redis
from rq import Queue, Worker

from .config import get_settings
from .db import init_db


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_db()
    conn = Redis.from_url(s.redis_url)
    Worker([Queue(s.queue_name, connection=conn)], connection=conn).work(with_scheduler=True)


if __name__ == "__main__":
    main()
