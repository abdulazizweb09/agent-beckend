from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.permissions import RBACPermission
from apps.api_docs import doc
from apps.audit.services import log_action
from drf_spectacular.utils import OpenApiExample, extend_schema_view

from .models import AIModel, AIProvider, UserAPIKey
from .serializers import AIModelSerializer, AIProviderSerializer, UserAPIKeySerializer
from .services import resolve_model_for_key, sync_user_key


@extend_schema_view(
    list=doc("List AI providers", access="Any authenticated user. Supports `search` and filters `is_active`, `provider_type`.", tag="AI Providers"),
    retrieve=doc("Get AI provider", access="Any authenticated user.", tag="AI Providers"),
    create=doc(
        "Create AI provider",
        access="Requires `providers.manage`. Slugs are unique; custom providers require an HTTP(S) `api_base_url`.",
        tag="AI Providers",
        examples=[OpenApiExample(
            "Create custom provider",
            value={"slug": "my-openai", "name": "My OpenAI", "provider_type": "custom", "api_base_url": "https://api.example.com/v1", "is_active": True, "supports_model_listing": True, "supports_usage": False},
            request_only=True,
        )],
    ),
    update=doc("Replace AI provider", access="Requires `providers.manage`.", tag="AI Providers"),
    partial_update=doc("Update AI provider", access="Requires `providers.manage`.", tag="AI Providers"),
    destroy=doc("Delete AI provider", access="Requires `providers.manage`. Its models and user API keys are removed too.", tag="AI Providers"),
)
class AIProviderViewSet(viewsets.ModelViewSet):
    queryset = AIProvider.objects.all().order_by("name")
    serializer_class = AIProviderSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {
        "list": None,
        "retrieve": None,
        "create": "providers.manage",
        "update": "providers.manage",
        "partial_update": "providers.manage",
        "destroy": "providers.manage",
    }
    search_fields = ("name", "slug", "provider_type")
    filterset_fields = ("is_active", "provider_type")

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), RBACPermission()]

    def perform_create(self, serializer):
        obj = serializer.save()
        log_action(self.request, "provider.create", "provider", obj.id, new_value={"slug": obj.slug})

    def perform_update(self, serializer):
        obj = serializer.save()
        log_action(self.request, "provider.update", "provider", obj.id, new_value={"slug": obj.slug})

    def perform_destroy(self, instance):
        provider_id, slug = instance.id, instance.slug
        instance.delete()
        log_action(self.request, "provider.delete", "provider", provider_id, old_value={"slug": slug})


@extend_schema_view(
    list=doc("List AI models", access="Any authenticated user. Supports `search`, filters `provider`, `is_active`, `supports_streaming` and ordering.", tag="AI Models"),
    retrieve=doc("Get AI model", access="Any authenticated user.", tag="AI Models"),
    create=doc("Create AI model", access="Requires `models.manage`. A provider can have only one model with the same `model_id`.", tag="AI Models",
        examples=[OpenApiExample("Create model", value={"provider": 1, "model_id": "gpt-4o-mini", "display_name": "GPT-4o mini", "is_active": True, "supports_streaming": True, "max_context_tokens": 128000, "tier": ""}, request_only=True)]),
    update=doc("Replace AI model", access="Requires `models.manage`.", tag="AI Models"),
    partial_update=doc("Update AI model", access="Requires `models.manage`.", tag="AI Models"),
    destroy=doc("Delete AI model", access="Requires `models.manage`.", tag="AI Models"),
)
class AIModelViewSet(viewsets.ModelViewSet):
    queryset = AIModel.objects.select_related("provider").all().order_by("provider__name", "model_id")
    serializer_class = AIModelSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {
        "create": "models.manage",
        "update": "models.manage",
        "partial_update": "models.manage",
        "destroy": "models.manage",
    }
    filterset_fields = ("provider", "is_active", "supports_streaming")
    search_fields = ("model_id", "display_name")
    ordering_fields = ("model_id", "display_name", "created_at")

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), RBACPermission()]

    def perform_create(self, serializer):
        obj = serializer.save()
        log_action(self.request, "model.create", "model", obj.id, new_value={"model_id": obj.model_id})

    def perform_update(self, serializer):
        obj = serializer.save()
        log_action(self.request, "model.update", "model", obj.id, new_value={"model_id": obj.model_id})

    def perform_destroy(self, instance):
        model_id, db_id = instance.model_id, instance.id
        instance.delete()
        log_action(self.request, "model.delete", "model", db_id, old_value={"model_id": model_id})


@extend_schema_view(
    list=doc("List my AI API keys", access="Any authenticated user (own keys only). Secrets are never returned; only `key_hint` (last 4 chars) is shown.", tag="API Keys"),
    retrieve=doc("Get my API key", access="Owner only.", tag="API Keys"),
    create=doc("Add and validate an AI API key", access="Any authenticated user. The key is validated against the provider and stored with AES-GCM encryption. The plan's allowed providers are enforced.", tag="API Keys",
        examples=[OpenApiExample("Add key", value={"provider": 1, "api_key": "sk-...", "label": "My key"}, request_only=True)]),
    update=doc("Replace my API key", access="Owner only. A new `api_key` re-encrypts and re-validates the key.", tag="API Keys"),
    partial_update=doc("Update my API key", access="Owner only. Change label, provider or rotate the key.", tag="API Keys"),
    destroy=doc("Delete my API key", access="Owner only.", tag="API Keys"),
)
class UserAPIKeyViewSet(viewsets.ModelViewSet):
    serializer_class = UserAPIKeySerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return UserAPIKey.objects.none()
        return UserAPIKey.objects.filter(user=self.request.user).select_related(
            "provider", "selected_model"
        ).order_by("-created_at")

    def perform_create(self, serializer):
        provider = serializer.validated_data.get("provider")
        if provider:
            from apps.subscriptions.services import active_subscription_for, enforce_plan_access

            sub = active_subscription_for(self.request.user)
            try:
                enforce_plan_access(sub, provider_id=provider.id, model_id=None)
            except ValueError as exc:
                from rest_framework.exceptions import ValidationError

                raise ValidationError({"provider": str(exc)})
        serializer.save(user=self.request.user)

    def destroy(self, request, *args, **kwargs):
        key = self.get_object()
        key_id = key.id
        key.delete()
        log_action(request, "apikey.delete", "api_key", key_id)
        return Response(status=204)

    @doc("Re-check API key connection", access="Owner only. Calls the provider and updates models, status and usage.", tag="API Keys")
    @action(detail=True, methods=["post"])
    def check(self, request, pk=None):
        key = self.get_object()
        sync_user_key(key)
        return Response(UserAPIKeySerializer(key).data)

    @doc("Select a model for the API key", access="Owner only. Accepts the database `model_id` or the provider model string. Enforces the plan's allowed models.", tag="API Keys")
    @action(detail=True, methods=["post"])
    def set_model(self, request, pk=None):
        key = self.get_object()
        model_ref = request.data.get("model_id") or request.data.get("model") or request.data.get("model_db_id")
        if model_ref in (None, ""):
            return Response({"detail": "model_id is required."}, status=400)
        model = resolve_model_for_key(key, model_ref)
        if not model:
            return Response({"detail": "Model not found for this provider."}, status=400)
        from apps.subscriptions.services import active_subscription_for, enforce_plan_access

        try:
            enforce_plan_access(active_subscription_for(request.user), provider_id=key.provider_id, model_id=model.id)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        key.selected_model = model
        key.save(update_fields=["selected_model", "updated_at"])
        return Response(UserAPIKeySerializer(key).data)
