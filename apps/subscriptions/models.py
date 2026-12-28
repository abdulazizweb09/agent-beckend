from django.db import models
from apps.accounts.models import User
from apps.ai_providers.models import AIProvider, AIModel


class Plan(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    currency = models.CharField(max_length=8, default="USD")
    duration_days = models.IntegerField(default=30)
    project_credits = models.IntegerField(default=3)
    active_projects_limit = models.IntegerField(default=1)
    available_providers = models.ManyToManyField(AIProvider, blank=True)
    available_models = models.ManyToManyField(AIModel, blank=True)
    priority = models.IntegerField(default=0)
    features = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    display_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_plan"
        ordering = ["display_order"]

    def __str__(self):
        return self.name


class Subscription(models.Model):
    STATUS_CHOICES = [("active", "Active"), ("expired", "Expired"), ("cancelled", "Cancelled"), ("pending", "Pending")]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="subscriptions")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    plan_snapshot = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending")
    started_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    project_credits_remaining = models.IntegerField(default=0)
    active_projects_used = models.IntegerField(default=0)
    granted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="granted_subscriptions")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_subscription"
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["status", "expires_at"]),
        ]

    def __str__(self):
        return f"{self.user.email} - {self.plan.slug}"
