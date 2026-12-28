from django.db import models
from apps.accounts.models import User
from apps.ai_providers.models import AIProvider, AIModel, UserAPIKey


class Project(models.Model):
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("planning", "Planning"),
        ("running", "Running"),
        ("paused", "Paused"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="projects")
    title = models.CharField(max_length=255)
    original_prompt = models.TextField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="draft")
    provider = models.ForeignKey(AIProvider, on_delete=models.SET_NULL, null=True, blank=True)
    model = models.ForeignKey(AIModel, on_delete=models.SET_NULL, null=True, blank=True)
    api_key = models.ForeignKey(UserAPIKey, on_delete=models.SET_NULL, null=True, blank=True)
    progress = models.IntegerField(default=0)
    current_task_id = models.CharField(max_length=64, blank=True)
    start_time = models.DateTimeField(null=True, blank=True)
    last_activity = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    chat = models.ForeignKey("chat.Chat", on_delete=models.SET_NULL, null=True, blank=True, related_name="projects")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "projects_project"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class ProjectPlan(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="plan")
    summary = models.TextField(blank=True)
    architecture = models.TextField(blank=True)
    raw_plan = models.JSONField(default=dict, blank=True)
    total_tasks = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "projects_plan"


class ProjectTask(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("skipped", "Skipped"),
    ]
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    step_id = models.CharField(max_length=64)
    order = models.IntegerField(default=0)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    requirements = models.TextField(blank=True)
    expected_result = models.TextField(blank=True)
    dependencies = models.JSONField(default=list, blank=True)
    complexity = models.CharField(max_length=16, default="medium")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending")
    retry_count = models.IntegerField(default=0)
    max_retries = models.IntegerField(default=3)
    output = models.TextField(blank=True)
    output_ref = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    locked = models.BooleanField(default=False)
    lock_token = models.CharField(max_length=64, blank=True)
    lock_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "projects_task"
        ordering = ["order"]
        unique_together = ("project", "step_id")
        indexes = [
            models.Index(fields=["project", "status"]),
            models.Index(fields=["status", "locked"]),
        ]

    def __str__(self):
        return f"{self.project_id}:{self.step_id}"


class ProjectMemory(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="memory")
    context_summary = models.TextField(blank=True)
    architecture_notes = models.TextField(blank=True)
    decisions = models.JSONField(default=list, blank=True)
    errors = models.JSONField(default=list, blank=True)
    retry_history = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "projects_memory"


class FinalAssembly(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="assembly")
    summary = models.TextField(blank=True)
    completed_tasks = models.JSONField(default=list, blank=True)
    failed_tasks = models.JSONField(default=list, blank=True)
    fixed_issues = models.JSONField(default=list, blank=True)
    final_output = models.TextField(blank=True)
    completion_date = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "projects_assembly"


class TaskExecutionLog(models.Model):
    task = models.ForeignKey(ProjectTask, on_delete=models.CASCADE, related_name="logs")
    message = models.TextField()
    level = models.CharField(max_length=16, default="info")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "projects_tasklog"
        ordering = ["created_at"]


class ProjectEvent(models.Model):
    """Persisted real-time event so clients can recover missed updates."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="events")
    event_id = models.CharField(max_length=64, unique=True)
    event_type = models.CharField(max_length=64)
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "projects_event"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["project", "-created_at"])]
