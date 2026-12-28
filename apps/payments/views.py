import mimetypes
import os
from datetime import timedelta

from django.db import transaction
from django.http import FileResponse
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, extend_schema_view

from apps.accounts.permissions import RBACPermission
from apps.api_docs import doc
from apps.audit.services import log_action
from apps.subscriptions.models import Plan, Subscription

from .models import PaymentRequest
from .serializers import PaymentRequestSerializer


def _can_review(user):
    return user.is_superuser or user.has_perm_code("payments.review")


@extend_schema_view(
    list=doc("List payment requests", access="Own payments. `payments.review` sees all. Supports `search` (user, reference, method), filters `status`, `plan`, `user`, ordering and pagination.", tag="Payments"),
    retrieve=doc("Get payment request", access="Owner or `payments.review`.", tag="Payments"),
    create=doc("Create a payment request", access="Any authenticated user. `amount` and `currency` are copied from the plan on the server and cannot be set by the client. Upload a receipt (JPG, PNG, WEBP, GIF or PDF, max 5 MB).", tag="Payments",
        examples=[OpenApiExample("Create payment", value={"plan": 2, "payment_method": "Bank transfer", "transaction_ref": "TX-12345", "comment": "Paid on Monday"}, request_only=True)]),
    update=doc("Update payment request", access="Owner can edit a pending request (plan, method, reference, receipt, comment). A reviewer can update only `admin_note` and `transaction_ref`.", tag="Payments"),
    partial_update=doc("Partially update payment request", access="Same rules as update.", tag="Payments"),
    destroy=doc("Delete payment request", access="Owner or `payments.review`. Approved payments cannot be deleted.", tag="Payments"),
)
class PaymentRequestViewSet(viewsets.ModelViewSet):
    serializer_class = PaymentRequestSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("status", "plan", "user")
    search_fields = ("user__email", "transaction_ref", "payment_method")
    ordering_fields = ("created_at", "amount", "reviewed_at")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PaymentRequest.objects.none()
        user = self.request.user
        qs = PaymentRequest.objects.select_related("user", "plan", "reviewed_by").all()
        if user.is_superuser or _can_review(user):
            return qs
        return qs.filter(user=user)

    def get_permissions(self):
        if self.action in ("approve", "reject"):
            return [permissions.IsAuthenticated(), RBACPermission()]
        return [permissions.IsAuthenticated()]

    permission_map = {"approve": "payments.review", "reject": "payments.review"}

    def perform_create(self, serializer):
        plan = serializer.validated_data["plan"]
        # Amount and currency always come from the plan server-side.
        payment = serializer.save(
            user=self.request.user,
            amount=plan.price,
            currency=plan.currency,
            status="pending",
            reviewed_by=None,
            reviewed_at=None,
            rejection_reason="",
            admin_note="",
        )
        log_action(self.request, "payment.create", "payment", payment.id, new_value={"plan": plan.slug})

    def update(self, request, *args, **kwargs):
        payment = self.get_object()
        is_reviewer = _can_review(request.user)
        if is_reviewer and payment.user_id != request.user.id:
            # Reviewers can only update the admin note and transaction reference.
            changed = False
            if "admin_note" in request.data:
                payment.admin_note = str(request.data.get("admin_note") or "")[:2000]
                changed = True
            if "transaction_ref" in request.data:
                payment.transaction_ref = str(request.data.get("transaction_ref") or "")[:255]
                changed = True
            if not changed:
                return Response({"detail": "Only admin_note and transaction_ref can be updated here."}, status=400)
            payment.save(update_fields=["admin_note", "transaction_ref", "updated_at"])
            log_action(request, "payment.update_note", "payment", payment.id, new_value={"admin_note": payment.admin_note})
            return Response(self.get_serializer(payment).data)
        if payment.user_id != request.user.id:
            return Response({"detail": "You can only edit your own payment requests."}, status=403)
        if payment.status != "pending":
            return Response({"detail": "Only pending payments can be edited."}, status=400)
        allowed = {"plan", "payment_method", "transaction_ref", "receipt", "comment"}
        data = {k: v for k, v in request.data.items() if k in allowed}
        serializer = self.get_serializer(payment, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        plan = serializer.validated_data.get("plan")
        if plan:
            serializer.save(amount=plan.price, currency=plan.currency)
        else:
            serializer.save()
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        payment = self.get_object()
        if payment.user_id != request.user.id and not _can_review(request.user):
            return Response({"detail": "Not allowed."}, status=403)
        if payment.status == "approved":
            return Response({"detail": "Approved payments cannot be deleted."}, status=400)
        payment_id = payment.id
        payment.delete()
        log_action(request, "payment.delete", "payment", payment_id)
        return Response(status=204)

    @doc("Download or preview a payment receipt", access="Owner or `payments.review`. Returns the file inline (image or PDF). Public `/media/receipts/` URLs are blocked.", tag="Payments", responses={200: OpenApiTypes.BINARY})
    @action(detail=True, methods=["get"], url_path="receipt")
    def receipt_file(self, request, pk=None):
        """Download or preview the uploaded receipt. Only the owner or a payment reviewer may access it."""
        payment = self.get_object()
        if payment.user_id != request.user.id and not _can_review(request.user):
            raise PermissionDenied("You cannot access this receipt.")
        if not payment.receipt:
            return Response({"detail": "No receipt uploaded."}, status=404)
        field = payment.receipt
        content_type = mimetypes.guess_type(field.name)[0] or "application/octet-stream"
        response = FileResponse(field.open("rb"), content_type=content_type)
        response["Content-Disposition"] = f'inline; filename="{os.path.basename(field.name)}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response

    @doc("Cancel a pending payment request", access="Owner or `payments.review`.", tag="Payments")
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        payment = self.get_object()
        if payment.status != "pending":
            return Response({"detail": "Only pending payments can be cancelled."}, status=400)
        payment.status = "cancelled"
        payment.save(update_fields=["status", "updated_at"])
        return Response(PaymentRequestSerializer(payment).data)

    @doc(
        "Approve a payment and activate the subscription",
        access="Requires `payments.review`. Atomic and idempotent-safe: only pending payments can be approved once. Creates the subscription and notifies the user.",
        tag="Payments",
        examples=[
            OpenApiExample("Approve request", value={"duration_days": 30, "admin_note": "Verified"}, request_only=True),
            OpenApiExample("Approve response", value={"detail": "Payment approved.", "subscription_id": 12, "payment": {"id": 4, "status": "approved"}}, response_only=True),
        ],
    )
    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        from apps.notifications.models import Notification

        with transaction.atomic():
            payment = PaymentRequest.objects.select_for_update().filter(id=pk).first()
            if not payment:
                return Response({"detail": "Payment not found."}, status=404)
            if payment.status != "pending":
                return Response({"detail": "Payment is already processed."}, status=400)
            plan = Plan.objects.get(id=payment.plan_id)
            try:
                duration = int(request.data.get("duration_days") or plan.duration_days)
            except (TypeError, ValueError):
                return Response({"detail": "Invalid duration."}, status=400)
            if duration <= 0:
                return Response({"detail": "Duration must be positive."}, status=400)
            payment.status = "approved"
            payment.reviewed_by = request.user
            payment.reviewed_at = timezone.now()
            payment.admin_note = str(request.data.get("admin_note", "") or "")[:2000]
            payment.save()
            sub = Subscription.objects.create(
                user=payment.user,
                plan=plan,
                plan_snapshot={
                    "name": plan.name,
                    "slug": plan.slug,
                    "price": str(plan.price),
                    "currency": plan.currency,
                    "duration_days": duration,
                    "project_credits": plan.project_credits,
                    "active_projects_limit": plan.active_projects_limit,
                    "features": plan.features,
                },
                status="active",
                started_at=timezone.now(),
                expires_at=timezone.now() + timedelta(days=duration),
                project_credits_remaining=plan.project_credits,
                active_projects_used=0,
                granted_by=request.user,
            )
        Notification.objects.create(
            user=payment.user,
            type="payment",
            title="Payment approved",
            message=f"Your subscription to {plan.name} is now active.",
            data={"subscription_id": sub.id, "payment_id": payment.id},
        )
        log_action(request, "payment.approve", "payment", payment.id, new_value={"subscription_id": sub.id})
        return Response({"detail": "Payment approved.", "subscription_id": sub.id, "payment": PaymentRequestSerializer(payment).data})

    @doc(
        "Reject a payment request",
        access="Requires `payments.review`. Only pending payments can be rejected. The user is notified with the reason.",
        tag="Payments",
        examples=[OpenApiExample("Reject request", value={"reason": "Receipt is unreadable", "admin_note": "Contact support"}, request_only=True)],
    )
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        from apps.notifications.models import Notification

        with transaction.atomic():
            payment = PaymentRequest.objects.select_for_update().filter(id=pk).first()
            if not payment:
                return Response({"detail": "Payment not found."}, status=404)
            if payment.status != "pending":
                return Response({"detail": "Payment is already processed."}, status=400)
            payment.status = "rejected"
            payment.reviewed_by = request.user
            payment.reviewed_at = timezone.now()
            payment.rejection_reason = str(request.data.get("reason", "") or request.data.get("rejection_reason", "") or "")[:2000]
            payment.admin_note = str(request.data.get("admin_note", "") or "")[:2000]
            payment.save()
        Notification.objects.create(
            user=payment.user,
            type="payment",
            title="Payment rejected",
            message=payment.rejection_reason or "Your payment was rejected.",
            data={"payment_id": payment.id},
        )
        log_action(request, "payment.reject", "payment", payment.id, new_value={"reason": payment.rejection_reason})
        return Response({"detail": "Payment rejected.", "payment": PaymentRequestSerializer(payment).data})
