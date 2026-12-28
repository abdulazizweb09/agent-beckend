from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import AIModel, AIProvider, UserAPIKey


class AIProviderSerializer(serializers.ModelSerializer):
    models_count = serializers.SerializerMethodField()
    keys_count = serializers.SerializerMethodField()

    class Meta:
        model = AIProvider
        fields = "__all__"
        read_only_fields = ("created_at", "updated_at", "models_count", "keys_count")

    @extend_schema_field(OpenApiTypes.INT)
    def get_models_count(self, obj) -> int:
        return obj.models.count()

    @extend_schema_field(OpenApiTypes.INT)
    def get_keys_count(self, obj) -> int:
        return obj.user_keys.count()

    def validate_slug(self, value):
        value = (value or "").strip().lower()
        qs = AIProvider.objects.filter(slug=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A provider with this slug already exists.")
        return value

    def validate_name(self, value):
        value = (value or "").strip()
        if len(value) < 2:
            raise serializers.ValidationError("Name is too short.")
        return value

    def validate_api_base_url(self, value):
        value = (value or "").strip()
        if value and not value.startswith(("http://", "https://")):
            raise serializers.ValidationError("URL must start with http:// or https://")
        return value

    def validate(self, attrs):
        ptype = attrs.get("provider_type", getattr(self.instance, "provider_type", None))
        base = attrs.get("api_base_url", getattr(self.instance, "api_base_url", ""))
        if ptype == AIProvider.CUSTOM and not base:
            raise serializers.ValidationError({"api_base_url": "Custom providers require an API base URL."})
        return attrs


class AIModelSerializer(serializers.ModelSerializer):
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    provider_slug = serializers.CharField(source="provider.slug", read_only=True)

    class Meta:
        model = AIModel
        fields = "__all__"
        read_only_fields = ("created_at",)
        # display_name is optional: it falls back to model_id when left empty.
        extra_kwargs = {"display_name": {"required": False, "allow_blank": True}}

    def validate_model_id(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("Model ID is required.")
        return value

    def validate_max_context_tokens(self, value):
        if value is None:
            return 8192
        if value < 256 or value > 100_000_000:
            raise serializers.ValidationError("Max context tokens must be between 256 and 100,000,000.")
        return value

    def validate(self, attrs):
        provider = attrs.get("provider", getattr(self.instance, "provider", None))
        model_id = attrs.get("model_id", getattr(self.instance, "model_id", None))
        if provider and model_id:
            qs = AIModel.objects.filter(provider=provider, model_id__iexact=model_id)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {"model_id": "This model already exists for the selected provider."}
                )
        if "display_name" in attrs and not (attrs["display_name"] or "").strip():
            attrs["display_name"] = model_id or ""
        if self.instance is None and not (attrs.get("display_name") or "").strip():
            attrs["display_name"] = model_id or ""
        return attrs


class UserAPIKeySerializer(serializers.ModelSerializer):
    api_key = serializers.CharField(write_only=True, required=False, allow_blank=False)
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    provider_slug = serializers.CharField(source="provider.slug", read_only=True)
    selected_model_detail = AIModelSerializer(source="selected_model", read_only=True)
    models = serializers.SerializerMethodField()

    class Meta:
        model = UserAPIKey
        fields = (
            "id", "provider", "provider_name", "provider_slug", "label", "api_key", "key_hint",
            "status", "selected_model", "selected_model_detail", "available_models", "models",
            "account_tier", "usage_info", "last_checked", "error_info", "created_at", "updated_at",
        )
        read_only_fields = (
            "key_hint", "status", "available_models", "account_tier", "usage_info",
            "last_checked", "error_info", "created_at", "updated_at",
        )

    @extend_schema_field(list)
    def get_models(self, obj) -> list:
        qs = AIModel.objects.filter(provider=obj.provider, is_active=True).order_by("-is_active", "model_id")
        return [
            {"id": m.id, "model_id": m.model_id, "display_name": m.display_name, "tier": m.tier}
            for m in qs[:500]
        ]

    def validate_provider(self, value):
        if not value.is_active:
            raise serializers.ValidationError("Provider is not active.")
        return value

    def create(self, validated_data):
        from .crypto import encrypt
        from .services import sync_user_key

        raw_key = validated_data.pop("api_key", None) or self.initial_data.get("api_key")
        if not raw_key:
            raise serializers.ValidationError({"api_key": "This field is required."})
        raw_key = str(raw_key).strip()
        if len(raw_key) < 8:
            raise serializers.ValidationError({"api_key": "API key is too short."})
        validated_data["encrypted_key"] = encrypt(raw_key)
        validated_data["key_hint"] = raw_key[-4:]
        obj = UserAPIKey.objects.create(**validated_data)
        sync_user_key(obj)
        return obj

    def update(self, instance, validated_data):
        from .crypto import encrypt
        from .services import sync_user_key

        raw_key = validated_data.pop("api_key", None)
        provider_changed = False
        for attr, val in validated_data.items():
            if attr == "provider" and val.id != instance.provider_id:
                provider_changed = True
            setattr(instance, attr, val)
        if raw_key:
            raw_key = str(raw_key).strip()
            if len(raw_key) < 8:
                raise serializers.ValidationError({"api_key": "API key is too short."})
            instance.encrypted_key = encrypt(raw_key)
            instance.key_hint = raw_key[-4:]
            instance.status = "unchecked"
        if provider_changed:
            instance.selected_model = None
        instance.save()
        if raw_key or provider_changed:
            sync_user_key(instance)
        return instance
