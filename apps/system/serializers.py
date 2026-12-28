import re

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import SystemSetting

SENSITIVE_KEY_PARTS = (
    "password", "secret", "token", "api_key", "apikey", "private_key", "encryption_key",
)
MASK_VALUE = "••••••"
SETTING_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,127}$")


def is_sensitive_key(key: str) -> bool:
    lowered = (key or "").lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


class SystemSettingSerializer(serializers.ModelSerializer):
    updated_by_email = serializers.CharField(source="updated_by.email", read_only=True)
    is_sensitive = serializers.SerializerMethodField()

    class Meta:
        model = SystemSetting
        fields = (
            "id", "key", "value", "description", "updated_by", "updated_by_email",
            "updated_at", "is_sensitive",
        )
        read_only_fields = ("updated_by", "updated_by_email", "updated_at", "is_sensitive")

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_sensitive(self, obj) -> bool:
        return is_sensitive_key(obj.key)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if is_sensitive_key(instance.key) and instance.value:
            data["value"] = MASK_VALUE
        return data

    def validate_key(self, value):
        value = (value or "").strip().lower()
        if not SETTING_KEY_RE.match(value):
            raise serializers.ValidationError(
                "Key must start with a letter and use 2-128 lowercase letters, digits, '_', '.' or '-'."
            )
        qs = SystemSetting.objects.filter(key__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A setting with this key already exists.")
        return value

    def validate(self, attrs):
        key = attrs.get("key") or getattr(self.instance, "key", "")
        if is_sensitive_key(key) and "value" in attrs:
            submitted = attrs.get("value")
            old = getattr(self.instance, "value", "") if self.instance else ""
            if submitted == MASK_VALUE or (submitted in ("", None) and old):
                # Do not overwrite a stored secret with the masked placeholder.
                attrs.pop("value", None)
        return attrs


class ApiExplorerTestSerializer(serializers.Serializer):
    method = serializers.CharField(required=False, default="GET")
    path = serializers.CharField()
    query = serializers.DictField(required=False)
    body = serializers.JSONField(required=False, allow_null=True)
    headers = serializers.DictField(required=False)
    confirm_dangerous = serializers.BooleanField(required=False)
