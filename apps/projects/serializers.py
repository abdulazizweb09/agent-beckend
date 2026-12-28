from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import FinalAssembly, Project, ProjectMemory, ProjectPlan, ProjectTask, TaskExecutionLog


class TaskLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskExecutionLog
        fields = ("id", "message", "level", "created_at")


class ProjectTaskSerializer(serializers.ModelSerializer):
    logs = TaskLogSerializer(many=True, read_only=True)
    duration_seconds = serializers.SerializerMethodField()

    class Meta:
        model = ProjectTask
        fields = "__all__"
        read_only_fields = (
            "project", "status", "retry_count", "output", "error", "started_at",
            "completed_at", "locked", "lock_token", "lock_expires_at",
        )

    @extend_schema_field(OpenApiTypes.NUMBER)
    def get_duration_seconds(self, obj) -> float | None:
        if obj.started_at and obj.completed_at:
            return round((obj.completed_at - obj.started_at).total_seconds(), 2)
        return None


class ProjectSerializer(serializers.ModelSerializer):
    tasks = ProjectTaskSerializer(many=True, read_only=True)
    progress = serializers.IntegerField(read_only=True)
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    model_id = serializers.CharField(source="model.model_id", read_only=True)
    user_email = serializers.CharField(source="user.email", read_only=True)
    task_counts = serializers.SerializerMethodField()
    api_key_label = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = "__all__"
        read_only_fields = (
            "user", "status", "progress", "current_task_id", "start_time",
            "last_activity", "completed_at", "error_message",
        )

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_task_counts(self, obj) -> dict:
        tasks = obj.tasks.all()
        counts = {"total": 0, "pending": 0, "running": 0, "completed": 0, "failed": 0, "skipped": 0}
        for t in tasks:
            counts["total"] += 1
            if t.status in counts:
                counts[t.status] += 1
        return counts

    @extend_schema_field(OpenApiTypes.STR)
    def get_api_key_label(self, obj) -> str:
        if obj.api_key:
            return obj.api_key.label or f"••••{obj.api_key.key_hint}"
        return ""


class CreateProjectSerializer(serializers.Serializer):
    prompt = serializers.CharField()
    title = serializers.CharField(required=False, allow_blank=True, max_length=255)
    provider_key_id = serializers.IntegerField(required=False)
    model_id = serializers.IntegerField(required=False)
    chat_id = serializers.IntegerField(required=False)

    def validate_prompt(self, value):
        value = value.strip()
        if len(value) < 10:
            raise serializers.ValidationError("Prompt is too short. Describe the project in at least 10 characters.")
        return value


class ProjectPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectPlan
        fields = "__all__"


class MemorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectMemory
        fields = "__all__"


class AssemblySerializer(serializers.ModelSerializer):
    class Meta:
        model = FinalAssembly
        fields = "__all__"
