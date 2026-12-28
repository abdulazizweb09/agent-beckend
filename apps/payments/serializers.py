import os

from django.conf import settings
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import PaymentRequest

ALLOWED_RECEIPT_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf"}
ALLOWED_RECEIPT_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf"}


class PaymentRequestSerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(source="user.email", read_only=True)
    plan_name = serializers.CharField(source="plan.name", read_only=True)
    plan_slug = serializers.CharField(source="plan.slug", read_only=True)
    reviewed_by_email = serializers.CharField(source="reviewed_by.email", read_only=True)
    receipt = serializers.FileField(write_only=True, required=False, allow_null=True)
    receipt_url = serializers.SerializerMethodField()

    class Meta:
        model = PaymentRequest
        fields = "__all__"
        read_only_fields = (
            "user", "amount", "currency", "status", "reviewed_by", "reviewed_at",
            "rejection_reason", "created_at", "updated_at", "receipt_url",
        )

    @extend_schema_field(OpenApiTypes.STR)
    def get_receipt_url(self, obj) -> str | None:
        """Protected receipt endpoint; requires the owner or payments.review permission."""
        if not obj.receipt:
            return None
        return f"/api/payments/{obj.id}/receipt/"

    def validate_plan(self, plan):
        if not plan.is_active:
            raise serializers.ValidationError("This plan is not active.")
        return plan

    def validate_receipt(self, file):
        if file is None:
            return file
        max_size = getattr(settings, "MAX_RECEIPT_SIZE", 5 * 1024 * 1024)
        if file.size > max_size:
            raise serializers.ValidationError(f"Receipt is too large. Max size is {max_size // (1024 * 1024)} MB.")
        content_type = getattr(file, "content_type", "") or ""
        if content_type and content_type not in ALLOWED_RECEIPT_TYPES:
            raise serializers.ValidationError("Unsupported file type. Use JPG, PNG, WEBP, GIF or PDF.")
        name = getattr(file, "name", "") or ""
        ext = os.path.splitext(name)[1].lower()
        if ext and ext not in ALLOWED_RECEIPT_EXTENSIONS:
            raise serializers.ValidationError("Unsupported file extension.")
        return file
