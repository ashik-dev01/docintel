"""Background job queue.

* `rq`     - Redis + RQ. Jobs survive API restarts, run on any number of worker
             containers (`docker compose up --scale worker=N`) and are retried with
             back-off on transient errors.
* `inline` - in-process thread pool for local development and tests (no Redis)."""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache

from .config import get_settings

log = logging.getLogger(__name__)
_inline_futures: dict[str, Future] = {}


@lru_cache
def _pool() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=get_settings().inline_workers, thread_name_prefix="docjob")


def _run_inline(document_id: str) -> None:
    from .pipeline.orchestrator import process_document

    try:
        process_document(document_id)
    except Exception:  # already recorded on the document
        log.exception("inline job failed")


def job_id_for(document_id: str, attempt: int) -> str:
    """Deterministic job id: lets the API store it *before* enqueueing (no write race)."""
    return f"doc-{document_id}-{attempt}"


def enqueue_document(document_id: str, job_id: str | None = None) -> str:
    s = get_settings()
    if s.queue_backend == "rq":
        from redis import Redis
        from rq import Queue, Retry

        q = Queue(s.queue_name, connection=Redis.from_url(s.redis_url))
        job = q.enqueue(
            "app.pipeline.orchestrator.process_document",
            document_id,
            job_timeout=s.job_timeout_seconds,
            retry=Retry(max=s.job_max_retries, interval=[15, 60]),
            result_ttl=86_400,
            failure_ttl=7 * 86_400,
            description=f"process {document_id}",
            job_id=job_id,
        )
        return job.id
    fut = _pool().submit(_run_inline, document_id)
    _inline_futures[document_id] = fut
    return job_id or f"inline-{document_id}"


def wait_inline(timeout: float = 120) -> None:
    """Test helper: block until all inline jobs have finished."""
    for fut in list(_inline_futures.values()):
        fut.result(timeout=timeout)
    _inline_futures.clear()


def queue_health() -> dict:
    s = get_settings()
    if s.queue_backend != "rq":
        return {"backend": "inline", "ok": True}
    try:
        from redis import Redis
        from rq import Queue

        r = Redis.from_url(s.redis_url, socket_connect_timeout=2)
        r.ping()
        return {"backend": "rq", "ok": True, "queued": len(Queue(s.queue_name, connection=r))}
    except Exception as exc:  # pragma: no cover - depends on infra
        return {"backend": "rq", "ok": False, "error": str(exc)}
