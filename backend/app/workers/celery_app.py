# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/workers/celery_app.py)
#   Purpose   : Celery application: broker/backend, queues (indexing, reports, default),
#               reliability settings and Beat schedule.
#   Data flow : DF-4, DF-6, DF-7
#   Input     : Redis broker
#   Output    : queued tasks
#   Used by   : worker and scheduler containers, enqueue helpers
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

from celery import Celery
from celery.signals import setup_logging

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery("pmij", broker=settings.celery_broker_url, backend=settings.celery_result_backend,
                    include=["app.workers.tasks"])
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    result_expires=86400,
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    task_time_limit=1800,
    task_soft_time_limit=1500,
    broker_connection_retry_on_startup=True,
    task_default_queue="default",
    task_routes={
        "app.workers.tasks.generate_report_task": {"queue": "reports"},
        "app.workers.tasks.index_document_task": {"queue": "indexing"},
    },
    beat_schedule={
        "dispatch-due-report-schedules": {"task": "app.workers.tasks.dispatch_schedules_task", "schedule": 60.0},
        "apply-retention-daily": {"task": "app.workers.tasks.retention_task", "schedule": 86400.0},
        "recover-stuck-documents": {"task": "app.workers.tasks.recover_stuck_task", "schedule": 600.0},
    },
)


@setup_logging.connect
def _logging(**_: object) -> None:
    from app.core.logging import configure_logging

    configure_logging(settings.log_level, settings.log_json)
