from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.ai_providers.models import AIModel, AIProvider

from .models import Plan, Subscription


class PlanSerializer(serializers.ModelSerializer):
    available_providers = serializers.PrimaryKeyRelatedField(
        many=True, queryset=AIProvider.objects.all(), required=False
    )
    available_models = serializers.PrimaryKeyRelatedField(
        many=True, queryset=AIModel.objects.all(), required=False
    )
    provider_names = serializers.SerializerMethodField()
    model_names = serializers.SerializerMethodField()

    class Meta:
        model = Plan
        fields = "__all__"
        read_only_fields = ("created_at", "updated_at", "provider_names", "model_names")

    @extend_schema_field(list)
    def get_provider_names(self, obj) -> list:
        return [p.name for p in obj.available_providers.all()]

    @extend_schema_field(list)
    def get_model_names(self, obj) -> list:
        return [f"{m.provider.slug}:{m.model_id}" for m in obj.available_models.select_related("provider")]

    def validate_slug(self, value):
        value = (value or "").strip().lower()
        qs = Plan.objects.filter(slug=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A plan with this slug already exists.")
        return value

    def validate_price(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("Price cannot be negative.")
        return value

    def validate_duration_days(self, value):
        if value is not None and value < 1:
            raise serializers.ValidationError("Duration must be at least 1 day.")
        return value

    def validate_project_credits(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("Project credits cannot be negative.")
        return value

    def validate_active_projects_limit(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("Active project limit cannot be negative.")
        return value

    def validate_currency(self, value):
        value = (value or "").strip().upper()
        if len(value) != 3:
            raise serializers.ValidationError("Use a 3-letter currency code like USD.")
        return value

    def validate(self, attrs):
        providers = attrs.get("available_providers")
        models = attrs.get("available_models")
        if providers is None and self.instance:
            providers = list(self.instance.available_providers.all())
        if models is None and self.instance:
            models = list(self.instance.available_models.all())
        if providers is not None and models:
            allowed = {p.id for p in providers}
            bad = [m.model_id for m in models if m.provider_id not in allowed]
            if bad:
                raise serializers.ValidationError(
                    {"available_models": "These models belong to providers that are not selected: " + ", ".join(bad)}
                )
        return attrs


class SubscriptionSerializer(serializers.ModelSerializer):
    plan = PlanSerializer(read_only=True)
    plan_id = serializers.PrimaryKeyRelatedField(source="plan", queryset=Plan.objects.all(), write_only=True, required=False)
    user_email = serializers.CharField(source="user.email", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    active_projects_used = serializers.SerializerMethodField()

    @extend_schema_field(OpenApiTypes.INT)
    def get_active_projects_used(self, obj) -> int:
        return obj.user.projects.filter(status__in=["planning", "running", "paused"]).count()

    class Meta:
        model = Subscription
        fields = "__all__"
        read_only_fields = (
            "user", "plan_snapshot", "status", "started_at", "expires_at",
            "project_credits_remaining", "active_projects_used", "granted_by",
            "created_at", "updated_at",
        )
