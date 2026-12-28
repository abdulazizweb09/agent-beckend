from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from drf_spectacular.utils import OpenApiExample, extend_schema_view

from apps.accounts.permissions import RBACPermission
from apps.api_docs import doc
from apps.audit.services import log_action

from .models import Notification
from .serializers import NotificationSerializer


@extend_schema_view(
    list=doc("List my notifications", access="Any authenticated user. Supports `search`, filters `is_read`, `type`, ordering and pagination.", tag="Notifications"),
    retrieve=doc("Get notification", access="Owner only.", tag="Notifications"),
    create=doc("Create notification", access="Any authenticated user (notifies self). `notifications.send` may set `user_id` to notify another user.", tag="Notifications"),
    update=doc("Replace notification", access="Owner only.", tag="Notifications"),
    partial_update=doc("Update notification", access="Owner only.", tag="Notifications"),
    destroy=doc("Delete notification", access="Owner only.", tag="Notifications"),
)
class NotificationViewSet(viewsets.ModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("is_read", "type")
    search_fields = ("title", "message")
    ordering_fields = ("created_at",)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        user = self.request.user
        qs = Notification.objects.select_related("user")
        if self.action in ("broadcast", "sent"):
            if user.is_superuser or user.has_perm_code("notifications.send"):
                return qs.all()
            return qs.none()
        return qs.filter(user=user)

    def perform_create(self, serializer):
        user = self.request.user
        target_id = self.request.data.get("user_id") or self.request.data.get("user")
        if target_id and (user.is_superuser or user.has_perm_code("notifications.send")):
            from apps.accounts.models import User

            target = User.objects.filter(id=target_id).first()
            if target:
                serializer.save(user=target)
                return
        serializer.save(user=user)

    @doc("Count my unread notifications", access="Any authenticated user.", tag="Notifications")
    @action(detail=False, methods=["get"])
    def unread_count(self, request):
        return Response({"count": Notification.objects.filter(user=request.user, is_read=False).count()})

    @doc("Mark all my notifications as read", access="Any authenticated user.", tag="Notifications")
    @action(detail=False, methods=["post"])
    def mark_all_read(self, request):
        Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        return Response({"detail": "ok"})

    @doc("Mark one notification as read", access="Owner only.", tag="Notifications")
    @action(detail=True, methods=["post"])
    def read(self, request, pk=None):
        n = self.get_object()
        n.is_read = True
        n.save(update_fields=["is_read"])
        return Response({"detail": "ok"})

    @doc("Notification history (admin)", access="Requires `notifications.send`. Supports `search`, `type` and pagination.", tag="Notifications")
    @action(detail=False, methods=["get"])
    def sent(self, request):
        user = request.user
        if not (user.is_superuser or user.has_perm_code("notifications.send")):
            return Response({"detail": "Permission denied."}, status=403)
        qs = Notification.objects.select_related("user").order_by("-created_at")
        search = request.query_params.get("search") or request.query_params.get("q")
        if search:
            qs = qs.filter(title__icontains=search) | qs.filter(message__icontains=search)
            qs = qs.distinct()
        ntype = request.query_params.get("type")
        if ntype:
            qs = qs.filter(type=ntype)
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(NotificationSerializer(page, many=True).data)
        return Response(NotificationSerializer(qs[:100], many=True).data)

    @doc("Broadcast a notification", access="Requires `notifications.send`. Sends one notification per active, non-blocked user. Optional `user_ids` limits targets.", tag="Notifications",
        examples=[OpenApiExample("Broadcast request", value={"title": "Maintenance", "message": "System updates tonight at 22:00 UTC.", "type": "system"}, request_only=True)])
    @action(detail=False, methods=["post"])
    def broadcast(self, request):
        user = request.user
        if not (user.is_superuser or user.has_perm_code("notifications.send")):
            return Response({"detail": "Permission denied."}, status=403)
        title = (request.data.get("title") or "").strip()
        message = (request.data.get("message") or "").strip()
        notif_type = request.data.get("type") or "system"
        if not title:
            return Response({"detail": "title is required."}, status=400)
        from apps.accounts.models import User

        qs = User.objects.filter(is_active=True, is_blocked=False)
        user_ids = request.data.get("user_ids")
        if user_ids:
            qs = qs.filter(id__in=user_ids)
        created = 0
        for u in qs:
            Notification.objects.create(user=u, type=notif_type, title=title[:255], message=message)
            created += 1
        log_action(
            request, "notification.broadcast", "notification", notif_type,
            new_value={"title": title[:255], "count": created},
        )
        return Response({"detail": f"Notification sent to {created} user(s).", "count": created})
