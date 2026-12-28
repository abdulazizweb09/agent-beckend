import json
import time
from urllib.parse import urlencode

from django.urls import Resolver404, resolve
from rest_framework import generics, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from drf_spectacular.utils import OpenApiExample, extend_schema_view

from apps.accounts.permissions import HasPermission, RBACPermission
from apps.api_docs import doc
from apps.audit.services import log_action

from .explorer import build_endpoint_inventory
from .models import SystemSetting
from .serializers import ApiExplorerTestSerializer, SystemSettingSerializer

PUBLIC_KEYS = ("site_name", "support_email", "registration_enabled", "google_login_enabled", "maintenance_mode")
SENSITIVE_KEYS = {"password", "api_key", "token", "access", "refresh", "secret", "encryption_key", "verification_token", "reset_token", "encrypted_key", "client_secret"}


def mask_sensitive(value, depth=0):
    if depth > 8:
        return value
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if any(s in k.lower() for s in SENSITIVE_KEYS):
                out[k] = "••••••"
            else:
                out[k] = mask_sensitive(v, depth + 1)
        return out
    if isinstance(value, list):
        return [mask_sensitive(v, depth + 1) for v in value[:200]]
    return value


@extend_schema_view(
    list=doc("List system settings", access="Requires `settings.manage`. Sensitive keys (password, secret, token, api_key...) are returned masked as `••••••`. Supports `search`.", tag="System Settings"),
    retrieve=doc("Get a system setting", access="Requires `settings.manage`. Sensitive values are masked.", tag="System Settings"),
    create=doc("Create a system setting", access="Requires `settings.manage`. Keys are unique lowercase identifiers. Sensitive values are never returned after save.", tag="System Settings",
        examples=[OpenApiExample("Create setting", value={"key": "maintenance_message", "value": "Back at 22:00 UTC", "description": "Shown during maintenance"}, request_only=True)]),
    update=doc("Replace a system setting", access="Requires `settings.manage`. Submitting the masked placeholder keeps the stored secret value.", tag="System Settings"),
    partial_update=doc("Update a system setting value or description", access="Requires `settings.manage`. Submitting the masked placeholder keeps the stored secret value.", tag="System Settings"),
    destroy=doc("Delete a system setting", access="Requires `settings.manage`.", tag="System Settings"),
)
class SystemSettingViewSet(viewsets.ModelViewSet):
    queryset = SystemSetting.objects.all().order_by("key")
    serializer_class = SystemSettingSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {
        "list": "settings.manage",
        "retrieve": "settings.manage",
        "create": "settings.manage",
        "update": "settings.manage",
        "partial_update": "settings.manage",
        "destroy": "settings.manage",
        "stats": [
            "settings.manage", "users.view", "payments.review",
            "projects.view_all", "subscriptions.manage", "audit.view",
        ],
        "api_explorer": "api_explorer.use",
    }
    search_fields = ("key", "description")
    pagination_class = None

    def get_permissions(self):
        if self.action in ("public", "health"):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated(), RBACPermission()]

    def perform_update(self, serializer):
        obj = serializer.save(updated_by=self.request.user)
        log_action(self.request, "setting.update", "setting", obj.key, new_value={"key": obj.key})

    def perform_create(self, serializer):
        obj = serializer.save(updated_by=self.request.user)
        log_action(self.request, "setting.create", "setting", obj.key, new_value={"key": obj.key})

    def perform_destroy(self, instance):
        key = instance.key
        instance.delete()
        log_action(self.request, "setting.delete", "setting", key, old_value={"key": key})

    @doc("Health check", access="Public. Checks the database connection.", tag="Health")
    @action(detail=False, methods=["get"], permission_classes=[permissions.AllowAny])
    def health(self, request):
        from django.db import connection

        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            db_ok = True
        except Exception:
            db_ok = False
        return Response({"status": "ok" if db_ok else "degraded", "database": db_ok})

    @doc("Public site configuration", access="Public. Returns only non-sensitive keys: site name, support email, registration/login flags and maintenance mode.", tag="System Settings")
    @action(detail=False, methods=["get"], permission_classes=[permissions.AllowAny])
    def public(self, request):
        data = {s.key: s.value for s in SystemSetting.objects.filter(key__in=PUBLIC_KEYS)}
        return Response(data)

    @doc("Platform statistics", access="Any admin permission: `settings.manage`, `users.view`, `payments.review`, `projects.view_all`, `subscriptions.manage` or `audit.view`.", tag="System Settings")
    @action(detail=False, methods=["get"])
    def stats(self, request):
        from django.contrib.auth import get_user_model
        from django.db.models import Sum

        from apps.ai_providers.models import UserAPIKey
        from apps.chat.models import Chat
        from apps.payments.models import PaymentRequest
        from apps.projects.models import Project
        from apps.subscriptions.models import Subscription

        User = get_user_model()
        return Response(
            {
                "users": User.objects.count(),
                "blocked_users": User.objects.filter(is_blocked=True).count(),
                "projects": Project.objects.count(),
                "running_projects": Project.objects.filter(status__in=["planning", "running"]).count(),
                "completed_projects": Project.objects.filter(status="completed").count(),
                "failed_projects": Project.objects.filter(status="failed").count(),
                "chats": Chat.objects.count(),
                "api_keys": UserAPIKey.objects.count(),
                "valid_api_keys": UserAPIKey.objects.filter(status="valid").count(),
                "active_subscriptions": Subscription.objects.filter(status="active").count(),
                "pending_payments": PaymentRequest.objects.filter(status="pending").count(),
                "approved_revenue": PaymentRequest.objects.filter(status="approved").aggregate(total=Sum("amount"))["total"] or 0,
            }
        )

    @doc("API endpoint inventory", access="Requires `api_explorer.use`. Built from the live OpenAPI schema and includes WebSocket documentation.", tag="API Explorer")
    @action(detail=False, methods=["get"], url_path="api-explorer")
    def api_explorer(self, request):
        data = build_endpoint_inventory(request)
        base = request.build_absolute_uri("/")[:-1]
        for e in data["endpoints"]:
            e["url"] = base + e["path"]
        return Response(data)


@doc("Execute an API request from the explorer", access="Requires `api_explorer.use`. Only internal `/api/` paths are allowed; DELETE needs `confirm_dangerous=true`; streaming and self-calls are blocked. Sensitive values in responses are masked.", tag="API Explorer")
class ApiExplorerTestView(generics.GenericAPIView):
    serializer_class = ApiExplorerTestSerializer
    permission_classes = (permissions.IsAuthenticated, HasPermission("api_explorer.use"))
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "api_explorer"

    def post(self, request):
        method = (request.data.get("method") or "GET").upper()
        path = (request.data.get("path") or "").strip()
        query = request.data.get("query") or {}
        body = request.data.get("body")
        extra_headers = request.data.get("headers") or {}

        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            return Response({"detail": "Unsupported method."}, status=400)
        if not path.startswith("/api/") or ".." in path or "://" in path:
            return Response({"detail": "Only internal /api/ paths are allowed."}, status=400)
        if path.startswith("/api/system/api-explorer"):
            return Response({"detail": "The API tester cannot call itself."}, status=400)
        base_path = path.split("?")[0]
        if method == "DELETE" and str(request.data.get("confirm_dangerous", "")).lower() not in ("true", "1", "yes"):
            return Response({"detail": "DELETE requests require confirm_dangerous=true."}, status=400)
        try:
            resolve(base_path)
        except Resolver404:
            return Response({"detail": f"Path not found: {base_path}"}, status=400)
        if "/stream/" in base_path:
            return Response({"detail": "Streaming endpoints are not supported in the API tester."}, status=400)

        if isinstance(query, dict) and query:
            qs = urlencode({k: v for k, v in query.items() if v not in (None, "")})
            if qs:
                path = f"{base_path}?{qs}"

        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(user=request.user)
        auth = request.META.get("HTTP_AUTHORIZATION")
        if auth:
            client.credentials(HTTP_AUTHORIZATION=auth)
        for k, v in (extra_headers or {}).items():
            if k.lower() in ("host", "content-type", "content-length", "authorization"):
                continue
            client.defaults[k.upper().replace("-", "_")] = str(v)

        data = body
        if method in ("GET", "DELETE") and body is None:
            data = None
        started = time.time()
        try:
            resp = client.generic(method, path, data=json.dumps(body) if body is not None else None, content_type="application/json")
        except Exception as exc:
            return Response({"detail": f"Request failed: {exc}"}, status=400)
        elapsed_ms = round((time.time() - started) * 1000, 2)

        # Read body safely.
        raw = b""
        try:
            if getattr(resp, "streaming", False):
                raw = b"".join(resp.streaming_content)
            else:
                raw = resp.content
        except Exception:
            raw = b""
        parsed = None
        text = ""
        try:
            text = raw[:200000].decode("utf-8", errors="replace")
            parsed = json.loads(text) if text else None
        except Exception:
            parsed = None
        body_out = mask_sensitive(parsed) if parsed is not None else (text[:20000] if text else None)
        headers = {}
        for k, v in dict(resp.headers or {}).items():
            if k.lower() in ("set-cookie", "authorization"):
                headers[k] = "••••••"
            else:
                headers[k] = str(v)[:500]
        log_action(request, "api_explorer.test", "endpoint", f"{method} {base_path}")
        return Response(
            {
                "status_code": resp.status_code,
                "elapsed_ms": elapsed_ms,
                "body": body_out,
                "headers": headers,
                "content_type": resp.get("Content-Type", ""),
            }
        )
