from rest_framework import permissions, viewsets

from drf_spectacular.utils import extend_schema_view

from apps.accounts.permissions import RBACPermission
from apps.api_docs import doc

from .models import AuditLog
from .serializers import AuditLogSerializer


@extend_schema_view(
    list=doc("List audit logs", access="Requires `audit.view`. Read-only. Supports `search` (action, target), filters `action`, `target_type`, `actor`, ordering and pagination.", tag="Audit Logs"),
    retrieve=doc("Get audit log entry with old and new values", access="Requires `audit.view`. Audit records cannot be edited or deleted through the API.", tag="Audit Logs"),
)
class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AuditLog.objects.select_related("actor").all().order_by("-created_at")
    serializer_class = AuditLogSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {"list": "audit.view", "retrieve": "audit.view"}
    filterset_fields = ("action", "target_type", "actor")
    search_fields = ("action", "target_type", "target_id")
    ordering_fields = ("created_at",)
