from datetime import timedelta

from django.db import transaction
from django.db.models import Count, F
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.permissions import RBACPermission
from apps.ai_providers.models import AIModel, UserAPIKey
from apps.api_docs import doc
from apps.audit.services import log_action
from drf_spectacular.utils import OpenApiExample, extend_schema_view

from .models import FinalAssembly, Project, ProjectMemory, ProjectPlan, ProjectTask
from .serializers import (
    AssemblySerializer,
    CreateProjectSerializer,
    MemorySerializer,
    ProjectPlanSerializer,
    ProjectSerializer,
    ProjectTaskSerializer,
)
from .services import cancel_project, pause_project, resume_project, retry_failed, retry_task
from . import tasks as project_tasks


@extend_schema_view(
    list=doc("List projects", access="Owner sees own projects. `projects.view_all` sees all projects. Supports `search`, filters `status`, `provider`, `model`, ordering and pagination.", tag="Projects"),
    retrieve=doc("Get project details with tasks", access="Owner or `projects.view_all`.", tag="Projects"),
    create=doc(
        "Create and start a project",
        access="Any authenticated user. Checks plan credits, active project limit and the plan's allowed providers/models. Starts background planning and task execution.",
        tag="Projects",
        examples=[OpenApiExample("Create project", value={"prompt": "Build a SaaS dashboard with billing and admin roles", "title": "SaaS dashboard", "provider_key_id": 1, "model_id": 1}, request_only=True)],
    ),
    update=doc("Update project title", access="Owner or `projects.manage`.", tag="Projects"),
    partial_update=doc("Update project title", access="Owner or `projects.manage`.", tag="Projects"),
    destroy=doc("Delete project", access="Owner or `projects.manage`.", tag="Projects"),
)
class ProjectViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("status", "provider", "model")
    search_fields = ("title", "original_prompt")
    ordering_fields = ("created_at", "updated_at", "progress", "last_activity")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Project.objects.none()
        user = self.request.user
        qs = Project.objects.select_related("user", "provider", "model", "api_key").prefetch_related(
            "tasks__logs"
        )
        if user.is_superuser or user.has_perm_code("projects.view_all"):
            return qs.all()
        return qs.filter(user=user)

    def create(self, request, *args, **kwargs):
        ser = CreateProjectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        user = request.user

        if d.get("provider_key_id"):
            key = UserAPIKey.objects.filter(id=d["provider_key_id"], user=user).select_related(
                "provider", "selected_model"
            ).first()
            if not key:
                return Response({"detail": "API key not found."}, status=400)
        else:
            key = (
                user.api_keys.filter(status="valid")
                .select_related("provider", "selected_model")
                .order_by(F("selected_model_id").desc(nulls_last=True), "-created_at")
                .first()
            )
        if not key:
            return Response(
                {"detail": "Add and validate an AI API key before starting a project."},
                status=400,
            )
        if key.status == "invalid":
            return Response({"detail": "Selected API key is invalid. Check it first."}, status=400)

        model = None
        if d.get("model_id"):
            model = AIModel.objects.filter(id=d["model_id"]).first()
            if not model:
                return Response({"detail": "Model not found."}, status=400)
            if model.provider_id != key.provider_id:
                return Response({"detail": "Model does not belong to the selected API key provider."}, status=400)
        else:
            model = key.selected_model
        if not model:
            return Response({"detail": "Select a model for the API key first."}, status=400)

        chat = None
        if d.get("chat_id"):
            from apps.chat.models import Chat

            chat = Chat.objects.filter(id=d["chat_id"], user=user).first()
        title = (d.get("title") or "").strip() or d["prompt"][:60]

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
                    return Response({"detail": "No project credits remaining. Upgrade your plan."}, status=400)
                plan_snapshot = sub.plan_snapshot or {}
                limit = plan_snapshot.get("active_projects_limit", sub.plan.active_projects_limit)
                active_count = Project.objects.filter(
                    user=user, status__in=["planning", "running", "paused"]
                ).count()
                if limit is not None and int(limit) > 0 and active_count >= int(limit):
                    return Response(
                        {"detail": f"Active project limit reached for your plan ({limit})."},
                        status=400,
                    )
                from apps.subscriptions.services import enforce_plan_access

                try:
                    enforce_plan_access(sub, provider_id=key.provider_id, model_id=model.id)
                except ValueError as exc:
                    return Response({"detail": str(exc)}, status=400)
                sub.project_credits_remaining -= 1
                sub.active_projects_used += 1
                sub.save(update_fields=["project_credits_remaining", "active_projects_used"])

            project = Project.objects.create(
                user=user,
                title=title,
                original_prompt=d["prompt"],
                api_key=key,
                model=model,
                provider=key.provider,
                chat=chat,
            )

        log_action(request, "project.create", "project", project.id, new_value={"title": project.title})
        project_tasks.run_project_task.delay(project.id)
        data = ProjectSerializer(Project.objects.prefetch_related("tasks__logs").get(id=project.id)).data
        return Response(data, status=status.HTTP_201_CREATED)

    def _check_manage(self, request, project):
        if project.user_id == request.user.id:
            return
        if not (request.user.is_superuser or request.user.has_perm_code("projects.manage")):
            raise PermissionDenied("You do not have permission to manage this project.")

    @doc("Pause project execution", access="Owner or `projects.manage`.", tag="Projects")
    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        p = self.get_object()
        self._check_manage(request, p)
        pause_project(p)
        log_action(request, "project.pause", "project", p.id)
        return Response({"detail": "Paused."})

    @doc("Resume project execution", access="Owner or `projects.manage`.", tag="Projects")
    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        p = self.get_object()
        self._check_manage(request, p)
        resume_project(p)
        log_action(request, "project.resume", "project", p.id)
        return Response({"detail": "Resumed."})

    @doc("Cancel project", access="Owner or `projects.manage`.", tag="Projects")
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        p = self.get_object()
        self._check_manage(request, p)
        cancel_project(p)
        log_action(request, "project.cancel", "project", p.id)
        return Response({"detail": "Cancelled."})

    @doc("Retry one task", access="Owner or `projects.manage`. Body: `{\"task_id\": <id>}`.", tag="Tasks")
    @action(detail=True, methods=["post"])
    def retry_task(self, request, pk=None):
        p = self.get_object()
        self._check_manage(request, p)
        task_id = request.data.get("task_id")
        task = ProjectTask.objects.filter(id=task_id, project=p).first()
        if not task:
            return Response({"detail": "Task not found."}, status=404)
        if task.status == "completed":
            return Response({"detail": "Task is already completed."}, status=400)
        retry_task(p, task)
        return Response({"detail": "Retry scheduled."})

    @doc("Retry all failed or skipped tasks", access="Owner or `projects.manage`.", tag="Tasks")
    @action(detail=True, methods=["post"])
    def retry_failed(self, request, pk=None):
        p = self.get_object()
        self._check_manage(request, p)
        count = retry_failed(p)
        log_action(request, "project.retry_failed", "project", p.id, new_value={"count": count})
        return Response({"detail": f"{count} task(s) scheduled for retry.", "count": count})

    @doc("List project tasks with logs", access="Owner or `projects.view_all`.", tag="Tasks")
    @action(detail=True, methods=["get"])
    def tasks(self, request, pk=None):
        p = self.get_object()
        return Response(ProjectTaskSerializer(p.tasks.prefetch_related("logs"), many=True).data)

    @doc("Get generated project plan", access="Owner or `projects.view_all`.", tag="Projects")
    @action(detail=True, methods=["get"])
    def plan(self, request, pk=None):
        p = self.get_object()
        pl = ProjectPlan.objects.filter(project=p).first()
        if not pl:
            return Response({"detail": "No plan yet."}, status=404)
        return Response(ProjectPlanSerializer(pl).data)

    @doc("Get project memory", access="Owner or `projects.view_all`.", tag="Project Memory")
    @action(detail=True, methods=["get"])
    def memory(self, request, pk=None):
        p = self.get_object()
        m = ProjectMemory.objects.filter(project=p).first()
        if not m:
            return Response({"detail": "No memory yet."}, status=404)
        return Response(MemorySerializer(m).data)

    @doc("Get final assembly", access="Owner or `projects.view_all`.", tag="Project Assembly")
    @action(detail=True, methods=["get"])
    def assembly(self, request, pk=None):
        p = self.get_object()
        a = FinalAssembly.objects.filter(project=p).first()
        if not a:
            return Response({"detail": "No assembly yet."}, status=404)
        return Response(AssemblySerializer(a).data)

    @doc("Replay project events", access="Owner or `projects.view_all`. Query: `limit` (max 200).", tag="Projects")
    @action(detail=True, methods=["get"])
    def events(self, request, pk=None):
        p = self.get_object()
        limit = min(int(request.query_params.get("limit", 50)), 200)
        events = list(p.events.order_by("-created_at")[:limit])
        return Response([e.data for e in reversed(events)])

    @doc("User dashboard data", access="Any authenticated user. Staff with `projects.view_all` see platform-wide stats.", tag="Projects")
    @action(detail=False, methods=["get"])
    def dashboard(self, request):
        user = request.user
        is_staff_view = user.is_superuser or user.has_perm_code("projects.view_all")
        qs = Project.objects.all() if is_staff_view else Project.objects.filter(user=user)
        now = timezone.now()

        sub = user.subscriptions.filter(status="active").order_by("-created_at").first()
        if sub and sub.expires_at and sub.expires_at <= now:
            sub.status = "expired"
            sub.save(update_fields=["status"])
            sub = None

        status_counts = {row["status"]: row["c"] for row in qs.values("status").annotate(c=Count("id"))}
        recent = qs.order_by("-created_at")[:6]
        total = qs.count()

        # Projects per month for the last 6 months (real data).
        months = []
        for i in range(5, -1, -1):
            ref = (now.replace(day=1) - timedelta(days=1) * 0)  # placeholder
            y = now.year
            m = now.month - i
            while m <= 0:
                m += 12
                y -= 1
            start = now.replace(year=y, month=m, day=1, hour=0, minute=0, second=0, microsecond=0)
            if m == 12:
                end = start.replace(year=y + 1, month=1)
            else:
                end = start.replace(month=m + 1)
            c = qs.filter(created_at__gte=start, created_at__lt=end).count()
            months.append({"label": start.strftime("%b"), "count": c})

        keys = user.api_keys.select_related("provider", "selected_model").order_by("-created_at")
        from apps.notifications.models import Notification

        notifications = list(
            Notification.objects.filter(user=user).order_by("-created_at")[:8].values(
                "id", "type", "title", "message", "is_read", "created_at"
            )
        )
        recent_serialized = ProjectSerializer(qs.prefetch_related("tasks").order_by("-created_at")[:6], many=True).data
        return Response(
            {
                "subscription": {
                    "id": sub.id,
                    "plan_name": sub.plan.name,
                    "plan_slug": sub.plan.slug,
                    "status": sub.status,
                    "expires_at": sub.expires_at,
                    "project_credits_remaining": sub.project_credits_remaining,
                    "active_projects_used": user.projects.filter(
                        status__in=["planning", "running", "paused"]
                    ).count(),
                    "plan_snapshot": sub.plan_snapshot,
                }
                if sub
                else None,
                "stats": {
                    "total": total,
                    "active": status_counts.get("planning", 0) + status_counts.get("running", 0) + status_counts.get("paused", 0),
                    "completed": status_counts.get("completed", 0),
                    "failed": status_counts.get("failed", 0),
                    "by_status": status_counts,
                },
                "recent_projects": recent_serialized,
                "monthly": months,
                "providers": [
                    {
                        "id": k.id,
                        "provider": k.provider.name,
                        "provider_slug": k.provider.slug,
                        "label": k.label,
                        "status": k.status,
                        "selected_model": k.selected_model.model_id if k.selected_model else None,
                        "last_checked": k.last_checked,
                    }
                    for k in keys
                ],
                "notifications": notifications,
            }
        )

    @doc("Task monitor (admin)", access="Requires `projects.view_all`. Supports `status`, `search`, `page`, `page_size`.", tag="Tasks")
    @action(detail=False, methods=["get"], url_path="admin/tasks")
    def admin_tasks(self, request):
        user = request.user
        if not (user.is_superuser or user.has_perm_code("projects.view_all")):
            return Response({"detail": "Permission denied."}, status=403)
        qs = ProjectTask.objects.select_related("project", "project__user").order_by("-updated_at")
        status_filter = request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        search = request.query_params.get("search")
        if search:
            qs = qs.filter(title__icontains=search)
        page = int(request.query_params.get("page", 1))
        size = min(int(request.query_params.get("page_size", 20)), 100)
        total = qs.count()
        start = (page - 1) * size
        items = qs[start : start + size]
        return Response(
            {
                "count": total,
                "results": [
                    {
                        "id": t.id,
                        "project_id": t.project_id,
                        "project_title": t.project.title,
                        "user_email": t.project.user.email,
                        "step_id": t.step_id,
                        "title": t.title,
                        "status": t.status,
                        "retry_count": t.retry_count,
                        "max_retries": t.max_retries,
                        "dependencies": t.dependencies,
                        "error": t.error[:300],
                        "started_at": t.started_at,
                        "completed_at": t.completed_at,
                        "duration_seconds": (
                            round((t.completed_at - t.started_at).total_seconds(), 2)
                            if t.started_at and t.completed_at
                            else None
                        ),
                        "updated_at": t.updated_at,
                    }
                    for t in items
                ],
            }
        )
