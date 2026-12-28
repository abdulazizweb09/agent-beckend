import json
import logging
import re
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.ai_providers.services import get_client_for_key
from apps.audit.services import log_action
from .models import (
    FinalAssembly,
    Project,
    ProjectMemory,
    ProjectPlan,
    ProjectTask,
    TaskExecutionLog,
)
from .realtime import send_project_event

logger = logging.getLogger(__name__)

TASK_LOCK_MINUTES = 30


class PlanGenerationError(Exception):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _setting_int(key: str, default: int) -> int:
    try:
        from apps.system.models import SystemSetting

        raw = SystemSetting.objects.filter(key=key).values_list("value", flat=True).first()
        return int(raw) if raw not in (None, "") else default
    except Exception:
        return default


def _notify(project: Project, notif_type: str, title: str, message: str, data=None):
    try:
        from apps.notifications.models import Notification

        Notification.objects.create(
            user=project.user, type=notif_type, title=title, message=message, data=data or {}
        )
    except Exception:
        logger.exception("Notification failed")


def _fallback_key(project: Project):
    if not project.api_key_id:
        return None
    from apps.ai_providers.models import UserAPIKey

    return (
        UserAPIKey.objects.filter(user=project.user, status="valid")
        .exclude(id=project.api_key_id)
        .exclude(selected_model__isnull=True)
        .select_related("provider", "selected_model")
        .first()
    )


def _ai_call(project: Project, system: str, user: str, max_tokens: int = 4000, allow_fallback: bool = True) -> str:
    if not project.api_key:
        raise RuntimeError("No API key selected for project.")
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

    def call_with(key, model):
        client = get_client_for_key(key)
        model_id = model.model_id if model else (key.selected_model.model_id if key.selected_model else "")
        if not model_id:
            raise RuntimeError("No model selected for API key.")
        return client.chat(messages, model=model_id, max_tokens=max_tokens)

    try:
        return call_with(project.api_key, project.model or project.api_key.selected_model)
    except Exception as primary_exc:
        if not allow_fallback:
            raise
        fb = _fallback_key(project)
        if not fb:
            raise primary_exc
        logger.warning("Primary AI call failed, trying fallback key: %s", primary_exc)
        try:
            return call_with(fb, fb.selected_model)
        except Exception:
            raise primary_exc


def _extract_json(raw: str):
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    # Find the outermost object.
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = text[start : end + 1]
    else:
        candidate = text
    return json.loads(candidate)


def _validate_plan(data) -> dict:
    if not isinstance(data, dict):
        raise PlanGenerationError("Plan is not a JSON object.")
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise PlanGenerationError("Plan has no tasks.")

    step_ids = []
    tasks = []
    used = set()
    for idx, t in enumerate(raw_tasks):
        if not isinstance(t, dict):
            raise PlanGenerationError(f"Task #{idx + 1} is not an object.")
        title = str(t.get("title") or "").strip()
        if not title:
            raise PlanGenerationError(f"Task #{idx + 1} has no title.")
        raw_sid = str(t.get("step_id") or f"step_{idx + 1}").strip()
        sid = re.sub(r"[^A-Za-z0-9_\-]", "_", raw_sid) or f"step_{idx + 1}"
        base_sid = sid
        n = 2
        while sid in used:
            sid = f"{base_sid}_{n}"
            n += 1
        used.add(sid)
        deps = t.get("dependencies") or []
        if isinstance(deps, str):
            deps = [deps]
        deps = [str(d).strip() for d in deps if str(d).strip()]
        tasks.append(
            {
                "step_id": sid,
                "title": title[:255],
                "description": str(t.get("description") or ""),
                "requirements": str(t.get("requirements") or ""),
                "expected_result": str(t.get("expected_result") or ""),
                "dependencies": deps,
                "complexity": str(t.get("complexity") or "medium").lower(),
            }
        )
        step_ids.append(sid)

    known = set(step_ids)
    for t in tasks:
        missing = [d for d in t["dependencies"] if d not in known]
        if missing:
            raise PlanGenerationError(
                f"Task {t['step_id']} depends on unknown step(s): {', '.join(missing)}."
            )

    # Topological sort + cycle detection (Kahn's algorithm).
    indegree = {t["step_id"]: len(set(t["dependencies"])) for t in tasks}
    by_id = {t["step_id"]: t for t in tasks}
    dependents = {sid: [] for sid in step_ids}
    for t in tasks:
        for d in set(t["dependencies"]):
            dependents[d].append(t["step_id"])
    queue = [sid for sid in step_ids if indegree[sid] == 0]
    ordered = []
    while queue:
        sid = queue.pop(0)
        ordered.append(by_id[sid])
        for nxt in dependents[sid]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if len(ordered) != len(tasks):
        raise PlanGenerationError("Task dependencies contain a cycle.")

    for i, t in enumerate(ordered):
        t["order"] = i
    return {
        "summary": str(data.get("summary") or ""),
        "architecture": str(data.get("architecture") or ""),
        "tasks": ordered,
    }


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------
def analyze_and_plan(project: Project) -> None:
    project.status = "planning"
    project.start_time = project.start_time or timezone.now()
    project.error_message = ""
    project.save(update_fields=["status", "start_time", "error_message"])
    send_project_event(project.id, "planning_started", {"status": "planning"})

    system = (
        "You are a senior software architect. Analyze the user's project request and produce a JSON plan. "
        "Return ONLY valid JSON, no markdown. Schema: "
        '{"summary": str, "architecture": str, "tasks": ['
        '{"step_id": str, "title": str, "description": str, "requirements": str, '
        '"expected_result": str, "dependencies": [str], "complexity": "low|medium|high"}]}. '
        "step_id values must be unique. dependencies must reference existing step_id values and form no cycles."
    )
    user = (
        f"Project request:\n{project.original_prompt}\n\n"
        "Create a detailed step-by-step plan. Number of tasks should match complexity "
        "(small 5-8, medium 10-20, large 20-50)."
    )
    raw = _ai_call(project, system, user, max_tokens=6000)
    plan_data = None
    last_error = None
    for attempt in range(2):
        try:
            if attempt == 0:
                parsed = _extract_json(raw)
            else:
                repair_system = (
                    "You fix invalid JSON plans. Return ONLY valid JSON matching the required schema. "
                    'Schema: {"summary": str, "architecture": str, "tasks": [{"step_id": str, "title": str, '
                    '"description": str, "requirements": str, "expected_result": str, "dependencies": [str], '
                    '"complexity": "low|medium|high"}]}'
                )
                repair_user = (
                    f"Fix this plan. Validation error: {last_error}\n\n"
                    f"Original request:\n{project.original_prompt}\n\n"
                    f"Previous output:\n{raw[:12000]}"
                )
                repaired = _ai_call(project, repair_system, repair_user, max_tokens=6000, allow_fallback=False)
                parsed = _extract_json(repaired)
            plan_data = _validate_plan(parsed)
            break
        except Exception as exc:
            last_error = str(exc)
            logger.warning("Plan validation attempt %s failed: %s", attempt + 1, exc)
    if plan_data is None:
        raise PlanGenerationError(f"Could not generate a valid plan: {last_error}")

    with transaction.atomic():
        plan, _ = ProjectPlan.objects.update_or_create(
            project=project,
            defaults={
                "summary": plan_data["summary"],
                "architecture": plan_data["architecture"],
                "raw_plan": plan_data,
                "total_tasks": len(plan_data["tasks"]),
            },
        )
        ProjectMemory.objects.update_or_create(
            project=project,
            defaults={
                "context_summary": plan_data["summary"],
                "architecture_notes": plan_data["architecture"],
            },
        )
        # Replace any stale pending tasks when planning again.
        project.tasks.filter(status__in=["pending", "failed", "skipped"]).delete()
        for t in plan_data["tasks"]:
            ProjectTask.objects.create(
                project=project,
                step_id=t["step_id"],
                order=t["order"],
                title=t["title"],
                description=t["description"],
                requirements=t["requirements"],
                expected_result=t["expected_result"],
                dependencies=t["dependencies"],
                complexity=t["complexity"],
                max_retries=_setting_int("max_task_retries", 3),
            )
        project.status = "running"
        project.progress = 0
        project.save(update_fields=["status", "progress"])

    send_project_event(project.id, "planning_completed", {"total_tasks": plan.total_tasks})
    _notify(
        project,
        "planning_completed",
        "Planning completed",
        f"Project {project.title} plan is ready with {plan.total_tasks} tasks.",
        {"project_id": project.id},
    )


# ---------------------------------------------------------------------------
# task execution
# ---------------------------------------------------------------------------
def _build_task_context(project: Project, task: ProjectTask) -> str:
    memory = getattr(project, "memory", None)
    parts = []
    if memory:
        if memory.context_summary:
            parts.append(f"Project summary: {memory.context_summary}")
        if memory.architecture_notes:
            parts.append(f"Architecture:\n{memory.architecture_notes[:3000]}")
        if memory.decisions:
            parts.append("Decisions: " + json.dumps(memory.decisions[-10:])[:1500])
    completed = list(project.tasks.filter(status="completed").order_by("order"))
    by_sid = {t.step_id: t for t in completed}
    deps = task.dependencies or []
    for dep in deps:
        t = by_sid.get(dep)
        if t:
            parts.append(f"[Dependency {dep}] {t.title}:\n{(t.output or '')[:8000]}")
    briefs = [
        f"- {t.step_id} {t.title}: {(t.output or '')[:300]}"
        for t in completed
        if t.step_id not in deps
    ]
    if briefs:
        parts.append("Other completed steps (brief):\n" + "\n".join(briefs))
    if memory and memory.errors:
        parts.append("Recent errors to avoid:\n" + json.dumps(memory.errors[-5:])[:1500])
    return "\n\n".join(parts)


def _claim_task(task_id: int) -> ProjectTask | None:
    now = timezone.now()
    with transaction.atomic():
        task = ProjectTask.objects.select_for_update().filter(id=task_id).first()
        if not task or task.status != "pending" or task.locked:
            return None
        token = secrets.token_hex(16)
        task.locked = True
        task.lock_token = token
        task.lock_expires_at = now + timedelta(minutes=TASK_LOCK_MINUTES)
        task.status = "running"
        task.started_at = now
        task.save(update_fields=["locked", "lock_token", "lock_expires_at", "status", "started_at", "updated_at"])
        return task


def _record_error(project: Project, task: ProjectTask, message: str):
    memory, _ = ProjectMemory.objects.get_or_create(project=project)
    errors = list(memory.errors or [])
    errors.append({"step_id": task.step_id, "error": message[:500], "at": timezone.now().isoformat()})
    memory.errors = errors[-50:]
    memory.save(update_fields=["errors", "updated_at"])


def _update_progress(project: Project):
    total = project.tasks.count()
    done = project.tasks.filter(status="completed").count()
    project.progress = int((done / total) * 100) if total else 0
    project.last_activity = timezone.now()
    project.save(update_fields=["progress", "last_activity"])


def execute_task(project: Project, task: ProjectTask) -> ProjectTask:
    task.status = "running"
    task.started_at = timezone.now()
    task.error = ""
    task.lock_expires_at = timezone.now() + timedelta(minutes=TASK_LOCK_MINUTES)
    task.save(update_fields=["status", "started_at", "error", "lock_expires_at", "updated_at"])
    send_project_event(
        project.id,
        "task_started",
        {"task_id": task.id, "step_id": task.step_id, "title": task.title, "status": "running"},
    )

    context = _build_task_context(project, task)
    system = (
        "You are an expert developer executing one step of a larger project. "
        "Produce the concrete deliverable for this step. Use markdown. Be thorough but focused. "
        "Build on the provided context and do not repeat already completed work."
    )
    user = (
        f"Project: {project.title}\nOriginal request: {project.original_prompt}\n\n"
        f"Context from previous steps:\n{context}\n\n"
        f"Current step: {task.step_id} - {task.title}\n"
        f"Description: {task.description}\n"
        f"Requirements: {task.requirements}\n"
        f"Expected result: {task.expected_result}\n"
        f"Dependencies: {task.dependencies}\n\n"
        "Produce the output for this step."
    )

    max_retries = task.max_retries if task.max_retries is not None else _setting_int("max_task_retries", 3)
    if task.retry_count > max_retries:
        task.retry_count = 0
    success = False
    error_message = ""
    try:
        out = _ai_call(project, system, user, max_tokens=4000)
        if not (out or "").strip():
            raise RuntimeError("Provider returned an empty response.")
        task.output = out
        task.status = "completed"
        task.completed_at = timezone.now()
        task.error = ""
        success = True
        TaskExecutionLog.objects.create(task=task, message="Task completed", level="info")
        send_project_event(project.id, "task_completed", {"task_id": task.id, "step_id": task.step_id, "status": "completed"})
    except Exception as exc:
        error_message = str(exc)
        task.retry_count += 1
        TaskExecutionLog.objects.create(task=task, message=error_message, level="error")
        _record_error(project, task, error_message)
        if task.retry_count <= max_retries:
            task.status = "pending"
            task.error = error_message
            TaskExecutionLog.objects.create(
                task=task,
                message=f"Retry {task.retry_count}/{max_retries} scheduled",
                level="warning",
            )
            send_project_event(
                project.id,
                "task_retry",
                {"task_id": task.id, "step_id": task.step_id, "retry": task.retry_count, "error": error_message[:200]},
            )
        else:
            task.status = "failed"
            task.error = error_message
            send_project_event(
                project.id,
                "task_failed",
                {"task_id": task.id, "step_id": task.step_id, "status": "failed", "error": error_message[:200]},
            )
            _notify(
                project,
                "task_failed",
                "Task failed",
                f"{task.title}: {error_message[:200]}",
                {"project_id": project.id, "task_id": task.id},
            )

    task.locked = False
    task.lock_token = ""
    task.lock_expires_at = None
    task.save(
        update_fields=[
            "status", "output", "error", "retry_count", "completed_at", "started_at",
            "locked", "lock_token", "lock_expires_at", "updated_at",
        ]
    )
    _update_progress(project)
    return task


def _run_pending_tasks(project: Project) -> None:
    """Execute ready pending tasks sequentially until paused/cancelled or none runnable."""
    guard = 0
    while guard < 10000:
        guard += 1
        project.refresh_from_db()
        if project.status in ("paused", "cancelled"):
            return
        tasks = list(project.tasks.all().order_by("order"))
        by_sid = {t.step_id: t for t in tasks}
        pending = [t for t in tasks if t.status == "pending"]
        if not pending:
            return

        # Skip tasks whose dependency failed permanently.
        skipped_any = False
        for t in pending:
            failed_deps = [
                d for d in (t.dependencies or [])
                if by_sid.get(d) and by_sid[d].status in ("failed", "skipped")
            ]
            if failed_deps:
                t.status = "skipped"
                t.error = f"Dependency failed: {', '.join(failed_deps)}"
                t.locked = False
                t.save(update_fields=["status", "error", "locked", "updated_at"])
                TaskExecutionLog.objects.create(task=t, message=t.error, level="error")
                skipped_any = True
        if skipped_any:
            continue

        candidates = [
            t for t in pending
            if all(by_sid.get(d) and by_sid[d].status == "completed" for d in (t.dependencies or []))
        ]
        if not candidates:
            # Deadlock (should not happen after cycle validation).
            for t in pending:
                t.status = "failed"
                t.error = "Dependency deadlock: required tasks never completed."
                t.locked = False
                t.save(update_fields=["status", "error", "locked", "updated_at"])
            return

        candidate = candidates[0]
        claimed = _claim_task(candidate.id)
        if not claimed:
            continue
        project.refresh_from_db()
        project.current_task_id = claimed.step_id
        project.last_activity = timezone.now()
        project.save(update_fields=["current_task_id", "last_activity"])
        execute_task(project, claimed)
        project.refresh_from_db()
        if project.status in ("paused", "cancelled"):
            return


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------
def assemble_project(project: Project, allow_fix_round: bool = True) -> None:
    project.refresh_from_db()
    if project.status in ("paused", "cancelled"):
        return
    tasks = list(project.tasks.all().order_by("order"))
    completed = [t for t in tasks if t.status == "completed"]
    failed = [t for t in tasks if t.status in ("failed", "skipped")]
    task_outputs = "\n\n".join(f"## {t.step_id} - {t.title}\n{(t.output or '')[:6000]}" for t in completed)
    system = (
        "You are a senior architect performing final assembly and review. "
        "Compare all step outputs against the original request. Find duplicates, conflicts and missing requirements. "
        "Return ONLY JSON with schema: "
        '{"summary": str, "issues": [str], "missing_requirements": [str], '
        '"fix_tasks": [{"title": str, "description": str, "requirements": str, "expected_result": str}], '
        '"final_output": str}. '
        "final_output must be a coherent markdown deliverable. Only add fix_tasks for critical gaps."
    )
    user = (
        f"Project: {project.title}\nOriginal request:\n{project.original_prompt}\n\n"
        f"Failed/skipped steps: {[t.step_id for t in failed]}\n\n"
        f"Step outputs:\n{task_outputs[:30000]}\n\n"
        "Produce the final assembly JSON."
    )
    summary = ""
    final_output = ""
    issues = []
    missing = []
    fix_tasks = []
    try:
        raw = _ai_call(project, system, user, max_tokens=6000, allow_fallback=True)
        try:
            parsed = _extract_json(raw)
            summary = str(parsed.get("summary") or "")
            final_output = str(parsed.get("final_output") or raw)
            issues = parsed.get("issues") or []
            if not isinstance(issues, list):
                issues = [str(issues)]
            missing = parsed.get("missing_requirements") or []
            if not isinstance(missing, list):
                missing = [str(missing)]
            fix_tasks = parsed.get("fix_tasks") or []
            if not isinstance(fix_tasks, list):
                fix_tasks = []
        except Exception:
            summary = raw[:2000]
            final_output = raw
    except Exception as exc:
        project.status = "failed"
        project.error_message = f"Final assembly failed: {exc}"
        project.completed_at = timezone.now()
        project.save(update_fields=["status", "error_message", "completed_at"])
        send_project_event(project.id, "project_failed", {"status": "failed", "error": str(exc)[:300]})
        _notify(project, "project_failed", "Project failed", f"Project {project.title} failed during assembly: {str(exc)[:200]}", {"project_id": project.id})
        return

    # Optional bounded fix round for critical gaps.
    if allow_fix_round and fix_tasks and project.tasks.count() < 200:
        existing = set(project.tasks.values_list("step_id", flat=True))
        max_order = max([t.order for t in tasks], default=0)
        created = 0
        for i, ft in enumerate(fix_tasks[:8]):
            if not isinstance(ft, dict) or not ft.get("title"):
                continue
            sid = f"fix_{i + 1}"
            while sid in existing:
                sid = f"{sid}_"
            existing.add(sid)
            created += 1
            ProjectTask.objects.create(
                project=project,
                step_id=sid,
                order=max_order + created,
                title=str(ft.get("title"))[:255],
                description=str(ft.get("description") or ""),
                requirements=str(ft.get("requirements") or ""),
                expected_result=str(ft.get("expected_result") or ""),
                dependencies=[],
                complexity="medium",
                max_retries=_setting_int("max_task_retries", 3),
            )
        if created:
            project.status = "running"
            project.save(update_fields=["status"])
            send_project_event(project.id, "fix_round_started", {"tasks": created})
            _run_pending_tasks(project)
            project.refresh_from_db()
            if project.status in ("paused", "cancelled"):
                return
            assemble_project(project, allow_fix_round=False)
            return

    all_tasks = list(project.tasks.all().order_by("order"))
    failed_now = [t for t in all_tasks if t.status in ("failed", "skipped")]
    completed_now = [t for t in all_tasks if t.status == "completed"]

    FinalAssembly.objects.update_or_create(
        project=project,
        defaults={
            "summary": summary[:4000],
            "completed_tasks": [t.step_id for t in completed_now],
            "failed_tasks": [t.step_id for t in failed_now],
            "fixed_issues": issues + missing,
            "final_output": final_output,
            "completion_date": timezone.now(),
        },
    )
    project.progress = 100
    project.current_task_id = ""
    project.completed_at = timezone.now()
    if failed_now:
        project.status = "failed"
        project.error_message = f"{len(failed_now)} task(s) failed or were skipped."
        send_project_event(project.id, "project_failed", {"status": "failed", "failed_tasks": len(failed_now)})
        _notify(project, "project_failed", "Project finished with errors", f"Project {project.title} has failed tasks.", {"project_id": project.id})
    else:
        project.status = "completed"
        project.error_message = ""
        send_project_event(project.id, "project_completed", {"status": "completed"})
        _notify(project, "project_completed", "Project completed", f"Project {project.title} completed.", {"project_id": project.id})
    project.save(update_fields=["status", "progress", "current_task_id", "error_message", "completed_at"])


# ---------------------------------------------------------------------------
# orchestration and controls
# ---------------------------------------------------------------------------
def run_project(project_id: int) -> None:
    project = Project.objects.filter(id=project_id).select_related("api_key", "model", "user").first()
    if not project:
        return
    if project.status in ("cancelled", "paused"):
        return
    if project.status == "failed" and not project.tasks.filter(status__in=["pending", "running"]).exists():
        return
    if not project.tasks.exists():
        try:
            analyze_and_plan(project)
        except Exception as exc:
            logger.exception("Planning failed for project %s", project.id)
            project.refresh_from_db()
            project.status = "failed"
            project.error_message = str(exc)
            project.completed_at = timezone.now()
            project.progress = 0
            project.save(update_fields=["status", "error_message", "completed_at", "progress"])
            send_project_event(project.id, "project_failed", {"status": "failed", "error": str(exc)[:300]})
            _notify(project, "project_failed", "Planning failed", f"Project {project.title}: {str(exc)[:200]}", {"project_id": project.id})
            return
        project.refresh_from_db()

    _run_pending_tasks(project)
    project.refresh_from_db()
    if project.status in ("paused", "cancelled", "failed"):
        return
    if not project.tasks.filter(status__in=["pending", "running"]).exists():
        assemble_project(project)


def pause_project(project: Project) -> None:
    project.status = "paused"
    project.save(update_fields=["status"])
    send_project_event(project.id, "project_paused", {"status": "paused"})
    _notify(project, "project_paused", "Project paused", f"Project {project.title} paused.", {"project_id": project.id})


def resume_project(project: Project) -> None:
    if project.status == "paused":
        project.status = "running"
        project.save(update_fields=["status"])
    send_project_event(project.id, "project_resumed", {"status": "running"})
    from apps.projects.tasks import run_project_task

    run_project_task.delay(project.id)


def cancel_project(project: Project) -> None:
    project.status = "cancelled"
    project.current_task_id = ""
    project.save(update_fields=["status", "current_task_id"])
    # Release any unfinished locks.
    project.tasks.filter(locked=True).update(locked=False, lock_token="", lock_expires_at=None)
    send_project_event(project.id, "project_cancelled", {"status": "cancelled"})


def retry_task(project: Project, task: ProjectTask) -> None:
    task.status = "pending"
    task.error = ""
    task.locked = False
    task.lock_token = ""
    task.lock_expires_at = None
    task.retry_count = 0
    task.save(update_fields=["status", "error", "locked", "lock_token", "lock_expires_at", "retry_count", "updated_at"])
    if project.status in ("failed", "completed"):
        project.status = "running"
        project.completed_at = None
        project.error_message = ""
        project.save(update_fields=["status", "completed_at", "error_message"])
    from apps.projects.tasks import run_project_task

    run_project_task.delay(project.id)


def create_project_for_user(user, prompt, key=None, model=None, chat=None, title=""):
    """Create a project with credit and active-project-limit checks.

    Raises ValueError with a user-facing message on failure.
    """
    if not key:
        raise ValueError("Add and validate an AI API key before starting a project.")
    if key.status == "invalid":
        raise ValueError("Selected API key is invalid. Check it first.")
    if not model:
        model = key.selected_model
    if not model:
        raise ValueError("Select a model for the API key first.")
    if model.provider_id != key.provider_id:
        raise ValueError("Model does not belong to the selected API key provider.")
    title = (title or "").strip()[:255] or prompt[:60]
    with transaction.atomic():
        sub = (
            user.subscriptions.select_for_update()
            .filter(status="active")
            .order_by("-created_at")
            .first()
        )
        if sub and sub.expires_at and sub.expires_at <= timezone.now():
            sub.status = "expired"
            sub.save(update_fields=["status"])
            sub = None
        if sub:
            if sub.project_credits_remaining <= 0:
                raise ValueError("No project credits remaining. Upgrade your plan.")
            snapshot = sub.plan_snapshot or {}
            limit = snapshot.get("active_projects_limit", sub.plan.active_projects_limit)
            active_count = Project.objects.filter(
                user=user, status__in=["planning", "running", "paused"]
            ).count()
            if limit is not None and int(limit) > 0 and active_count >= int(limit):
                raise ValueError(f"Active project limit reached for your plan ({limit}).")
            from apps.subscriptions.services import enforce_plan_access

            enforce_plan_access(sub, provider_id=key.provider_id, model_id=model.id)
            sub.project_credits_remaining -= 1
            sub.active_projects_used += 1
            sub.save(update_fields=["project_credits_remaining", "active_projects_used"])
        project = Project.objects.create(
            user=user,
            title=title,
            original_prompt=prompt,
            api_key=key,
            model=model,
            provider=key.provider,
            chat=chat,
        )
    return project


def retry_failed(project: Project) -> int:
    qs = project.tasks.filter(status__in=["failed", "skipped"])
    count = qs.update(status="pending", error="", retry_count=0, locked=False, lock_token="", lock_expires_at=None)
    if count:
        project.status = "running"
        project.completed_at = None
        project.error_message = ""
        project.save(update_fields=["status", "completed_at", "error_message"])
        from apps.projects.tasks import run_project_task

        run_project_task.delay(project.id)
    return count
