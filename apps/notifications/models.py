from django.db import models
from apps.accounts.models import User


class Notification(models.Model):
    TYPE_CHOICES = [
        ("project_started", "Project Started"),
        ("planning_completed", "Planning Completed"),
        ("task_failed", "Task Failed"),
        ("project_paused", "Project Paused"),
        ("project_completed", "Project Completed"),
        ("project_failed", "Project Failed"),
        ("payment", "Payment"),
        ("subscription", "Subscription"),
        ("system", "System"),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    type = models.CharField(max_length=32, choices=TYPE_CHOICES, default="system")
    title = models.CharField(max_length=255)
    message = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "notifications_notification"
        ordering = ["-created_at"]
