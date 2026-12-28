import logging
from datetime import timedelta

from celery import shared_task
from django.core.cache import cache
from django.utils import timezone

from .models import Project, ProjectTask
from .services import run_project, TASK_LOCK_MINUTES

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=60, acks_late=True)
def run_project_task(self, project_id):
    # Distributed-ish lock to avoid two workers running the same project.
    lock_key = f"project_run_lock_{project_id}"
    if not cache.add(lock_key, "1", timeout=60 * 60):
        # Another worker is active; make sure it is not stale.
        logger.info("Project %s is already being processed", project_id)
        return
    try:
        run_project(project_id)
    except Exception as exc:
        logger.exception("Project run failed")
        try:
            self.retry(exc=exc)
        except Exception:
            Project.objects.filter(id=project_id).update(status="failed", error_message=str(exc))
    finally:
        cache.delete(lock_key)


@shared_task
def recover_stale_tasks():
    """Recover after a worker crash: release expired locks and resume projects."""
    now = timezone.now()
    stale = ProjectTask.objects.filter(
        locked=True, lock_expires_at__lt=now
    )
    for task in stale:
        if task.status == "running":
            task.status = "pending"
        task.locked = False
        task.lock_token = ""
        task.lock_expires_at = None
        task.save(update_fields=["status", "locked", "lock_token", "lock_expires_at", "updated_at"])

    # Running tasks without a lock are also orphaned.
    orphans = ProjectTask.objects.filter(
        status="running", locked=False, updated_at__lt=now - timedelta(minutes=TASK_LOCK_MINUTES)
    )
    for task in orphans:
        task.status = "pending"
        task.save(update_fields=["status", "updated_at"])

    active_projects = Project.objects.filter(status__in=["planning", "running"]).values_list("id", flat=True)
    for pid in list(active_projects):
        if not cache.add(f"project_run_lock_{pid}", "1", timeout=60):
            continue
        cache.delete(f"project_run_lock_{pid}")
        run_project_task.delay(pid)


@shared_task
def resume_pending_projects():
    for pid in Project.objects.filter(status__in=["running", "planning"]).values_list("id", flat=True):
        run_project_task.delay(pid)
