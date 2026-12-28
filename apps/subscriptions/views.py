from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.permissions import RBACPermission
from apps.api_docs import doc
from apps.audit.services import log_action
from drf_spectacular.utils import OpenApiExample, extend_schema_view

from .models import Plan, Subscription
from .serializers import PlanSerializer, SubscriptionSerializer


def _is_sub_manager(user):
    return bool(user and (user.is_superuser or user.has_perm_code("subscriptions.manage")))


def _snapshot(plan, duration):
    return {
        "name": plan.name,
        "slug": plan.slug,
        "price": str(plan.price),
        "currency": plan.currency,
        "duration_days": duration,
        "project_credits": plan.project_credits,
        "active_projects_limit": plan.active_projects_limit,
        "features": plan.features,
    }


@extend_schema_view(
    list=doc("List plans", access="Public. Returns active plans to anonymous users; admins with `plans.manage` also see inactive plans.", tag="Plans"),
    retrieve=doc("Get plan", access="Public for active plans.", tag="Plans"),
    create=doc(
        "Create plan",
        access="Requires `plans.manage`. Numeric fields must be non-negative (`duration_days` >= 1). `available_models` must belong to the selected `available_providers`.",
        tag="Plans",
        examples=[OpenApiExample(
            "Create plan",
            value={
                "name": "Business", "slug": "business", "description": "For teams", "price": "49.00", "currency": "USD",
                "duration_days": 30, "project_credits": 50, "active_projects_limit": 5, "priority": 2,
                "display_order": 3, "features": ["50 credits", "5 active projects"], "available_providers": [1],
                "available_models": [1], "is_active": True,
            },
            request_only=True,
        )],
    ),
    update=doc("Replace plan", access="Requires `plans.manage`.", tag="Plans"),
    partial_update=doc("Update plan or toggle `is_active`", access="Requires `plans.manage`.", tag="Plans"),
    destroy=doc("Delete plan", access="Requires `plans.manage`. Plans with subscriptions cannot be deleted; deactivate them instead.", tag="Plans"),
)
class PlanViewSet(viewsets.ModelViewSet):
    queryset = Plan.objects.prefetch_related("available_providers", "available_models").all()
    serializer_class = PlanSerializer
    pagination_class = None
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {
        "create": "plans.manage",
        "update": "plans.manage",
        "partial_update": "plans.manage",
        "destroy": "plans.manage",
    }
    filterset_fields = ("is_active",)
    search_fields = ("name", "slug")

    def get_queryset(self):
        qs = super().get_queryset()
        user = getattr(self.request, "user", None)
        if user and user.is_authenticated and (user.is_superuser or user.has_perm_code("plans.manage")):
            return qs
        return qs.filter(is_active=True)

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated(), RBACPermission()]

    def perform_create(self, serializer):
        plan = serializer.save()
        log_action(self.request, "plan.create", "plan", plan.id, new_value={"slug": plan.slug})

    def perform_update(self, serializer):
        plan = serializer.save()
        log_action(self.request, "plan.update", "plan", plan.id, new_value={"slug": plan.slug})

    def destroy(self, request, *args, **kwargs):
        plan = self.get_object()
        if plan.subscription_set.exists():
            return Response({"detail": "Plan has subscriptions and cannot be deleted. Deactivate it instead."}, status=400)
        plan_id, slug = plan.id, plan.slug
        plan.delete()
        log_action(request, "plan.delete", "plan", plan_id, old_value={"slug": slug})
        return Response(status=204)


@extend_schema_view(
    list=doc("List subscriptions", access="Own subscriptions. `subscriptions.manage` sees all. Supports `search` (user), filters `status`, `plan`, `user`, ordering and pagination.", tag="Subscriptions"),
    retrieve=doc("Get subscription", access="Owner or `subscriptions.manage`.", tag="Subscriptions"),
    create=doc("Create subscription", access="Requires `subscriptions.manage`.", tag="Subscriptions"),
    update=doc("Replace subscription", access="Requires `subscriptions.manage`.", tag="Subscriptions"),
    partial_update=doc("Update subscription", access="Requires `subscriptions.manage`. Prefer the grant/change_plan/extend/revoke actions.", tag="Subscriptions"),
    destroy=doc("Delete subscription", access="Requires `subscriptions.manage`.", tag="Subscriptions"),
)
class SubscriptionViewSet(viewsets.ModelViewSet):
    serializer_class = SubscriptionSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {
        "create": "subscriptions.manage",
        "update": "subscriptions.manage",
        "partial_update": "subscriptions.manage",
        "destroy": "subscriptions.manage",
        "grant": "subscriptions.manage",
        "change_plan": "subscriptions.manage",
        "extend": "subscriptions.manage",
        "revoke": "subscriptions.manage",
    }
    filterset_fields = ("status", "plan", "user")
    search_fields = ("user__email", "user__username")
    ordering_fields = ("created_at", "expires_at")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Subscription.objects.none()
        user = self.request.user
        qs = Subscription.objects.select_related("user", "plan").all()
        if _is_sub_manager(user):
            return qs
        return qs.filter(user=user)

    def get_permissions(self):
        if self.action in ("list", "retrieve", "me", "stats"):
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), RBACPermission()]

    @doc("Get my current subscription", access="Any authenticated user.", tag="Subscriptions")
    @action(detail=False, methods=["get"])
    def me(self, request):
        sub = (
            Subscription.objects.filter(user=request.user, status="active")
            .select_related("plan")
            .order_by("-created_at")
            .first()
        )
        now = timezone.now()
        if sub and sub.expires_at and sub.expires_at <= now:
            sub.status = "expired"
            sub.save(update_fields=["status"])
            sub = None
        if not sub:
            sub = Subscription.objects.filter(user=request.user).select_related("plan").order_by("-created_at").first()
        if not sub:
            return Response({}, status=200)
        return Response(SubscriptionSerializer(sub).data)

    @doc("Grant a plan to a user", access="Requires `subscriptions.manage`. Creates a new active subscription and notifies the user.", tag="Subscriptions",
        examples=[OpenApiExample("Grant request", value={"user_id": 5, "plan_id": 2, "duration_days": 30}, request_only=True)])
    @action(detail=True, methods=["post"])
    def grant(self, request, pk=None):
        from apps.accounts.models import User
        from apps.notifications.models import Notification

        user_id = request.data.get("user_id") or pk
        plan_id = request.data.get("plan_id")
        user = User.objects.filter(id=user_id).first()
        plan = Plan.objects.filter(id=plan_id).first()
        if not user or not plan:
            return Response({"detail": "Valid user_id and plan_id are required."}, status=400)
        try:
            duration = int(request.data.get("duration_days") or plan.duration_days)
        except (TypeError, ValueError):
            return Response({"detail": "Invalid duration."}, status=400)
        if duration <= 0:
            return Response({"detail": "Duration must be positive."}, status=400)
        with transaction.atomic():
            sub = Subscription.objects.create(
                user=user,
                plan=plan,
                plan_snapshot=_snapshot(plan, duration),
                status="active",
                started_at=timezone.now(),
                expires_at=timezone.now() + timedelta(days=duration),
                project_credits_remaining=plan.project_credits,
                active_projects_used=0,
                granted_by=request.user,
            )
        Notification.objects.create(
            user=user, type="subscription", title="Subscription granted",
            message=f"Plan {plan.name} granted for {duration} days.",
        )
        log_action(request, "subscription.grant", "subscription", sub.id, new_value={"user_id": user.id, "plan": plan.slug})
        return Response(SubscriptionSerializer(sub).data)

    @doc("Change the plan of a subscription", access="Requires `subscriptions.manage`. Resets credits to the new plan and refreshes the snapshot.", tag="Subscriptions",
        examples=[OpenApiExample("Change plan request", value={"plan_id": 3}, request_only=True)])
    @action(detail=True, methods=["post"])
    def change_plan(self, request, pk=None):
        sub = self.get_object()
        plan = Plan.objects.filter(id=request.data.get("plan_id")).first()
        if not plan:
            return Response({"detail": "Plan not found."}, status=400)
        old_plan = sub.plan.slug
        with transaction.atomic():
            sub.plan = plan
            sub.plan_snapshot = _snapshot(plan, plan.duration_days)
            sub.project_credits_remaining = plan.project_credits
            if sub.status == "cancelled":
                sub.status = "active"
            sub.save()
        log_action(
            request, "subscription.change_plan", "subscription", sub.id,
            old_value={"plan": old_plan}, new_value={"plan": plan.slug},
        )
        return Response(SubscriptionSerializer(sub).data)

    @doc("Extend a subscription", access="Requires `subscriptions.manage`. Body: `{\"days\": 30}`. Extends from current expiry or now and reactivates it.", tag="Subscriptions",
        examples=[OpenApiExample("Extend request", value={"days": 30}, request_only=True)])
    @action(detail=True, methods=["post"])
    def extend(self, request, pk=None):
        sub = self.get_object()
        try:
            days = int(request.data.get("days") or request.data.get("duration_days") or 0)
        except (TypeError, ValueError):
            days = 0
        if days <= 0:
            return Response({"detail": "Provide a positive number of days."}, status=400)
        now = timezone.now()
        base = sub.expires_at if sub.expires_at and sub.expires_at > now else now
        old_expiry = sub.expires_at
        sub.expires_at = base + timedelta(days=days)
        if sub.status != "active":
            sub.status = "active"
        sub.save(update_fields=["expires_at", "status", "updated_at"])
        log_action(
            request, "subscription.extend", "subscription", sub.id,
            old_value={"expires_at": old_expiry}, new_value={"expires_at": sub.expires_at, "days": days},
        )
        return Response(SubscriptionSerializer(sub).data)

    @doc("Revoke (cancel) a subscription", access="Requires `subscriptions.manage`.", tag="Subscriptions")
    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        sub = self.get_object()
        if sub.status == "cancelled":
            return Response({"detail": "Subscription is already cancelled."}, status=400)
        old_status = sub.status
        sub.status = "cancelled"
        sub.save(update_fields=["status", "updated_at"])
        log_action(
            request, "subscription.revoke", "subscription", sub.id,
            old_value={"status": old_status}, new_value={"status": "cancelled"},
        )
        return Response(SubscriptionSerializer(sub).data)

    @doc("Subscription statistics", access="Requires `subscriptions.manage`.", tag="Subscriptions")
    @action(detail=False, methods=["get"])
    def stats(self, request):
        user = request.user
        if not _is_sub_manager(user):
            return Response({"detail": "Permission denied."}, status=403)
        now = timezone.now()
        return Response(
            {
                "active": Subscription.objects.filter(status="active", expires_at__gt=now).count(),
                "expired": Subscription.objects.filter(status="expired").count(),
                "total": Subscription.objects.count(),
                "expiring_soon": Subscription.objects.filter(
                    status="active", expires_at__gt=now, expires_at__lte=now + timedelta(days=7)
                ).count(),
            }
        )
