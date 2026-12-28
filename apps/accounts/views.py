import logging
import secrets
from datetime import timedelta

import requests as http_requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from rest_framework import generics, mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from drf_spectacular.utils import OpenApiExample, extend_schema_view
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.accounts.services import frontend_link, send_email
from apps.api_docs import doc
from apps.audit.services import log_action

from .models import EmailVerificationToken, PasswordResetToken, Permission, Role, UserProfile
from .permissions import HasPermission, IsAdmin, IsSuperAdmin, RBACPermission
from .serializers import (
    AdminUserCreateSerializer,
    AdminUserUpdateSerializer,
    ChangePasswordSerializer,
    CustomTokenSerializer,
    EmptySerializer,
    ForgotPasswordSerializer,
    GoogleConfigSerializer,
    GoogleLoginSerializer,
    LogoutSerializer,
    PermissionSerializer,
    ProfileUpdateSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
    RoleSerializer,
    UserSerializer,
    VerifyEmailSerializer,
    is_super_admin_user,
)

User = get_user_model()
logger = logging.getLogger(__name__)


def _issue_verification(user):
    token = secrets.token_urlsafe(32)
    EmailVerificationToken.objects.create(
        user=user, token=token, expires_at=timezone.now() + timedelta(hours=24)
    )
    link = frontend_link(f"/verify-email?token={token}")
    send_email(
        "Verify your email",
        f"Hello {user.username},\n\nVerify your email address: {link}\n\nThis link expires in 24 hours.",
        user.email,
    )
    return token


def _registration_enabled():
    """Admin setting overrides the deploy-time default."""
    try:
        from apps.system.models import SystemSetting

        val = SystemSetting.objects.filter(key="registration_enabled").values_list("value", flat=True).first()
        if val is not None:
            return str(val).strip().lower() not in ("false", "0", "no", "off", "disabled")
    except Exception:
        pass
    return bool(getattr(settings, "ALLOW_REGISTRATION", True))


@doc(
    "Register a new user",
    access="Public (no token). Disabled when the `registration_enabled` setting is false.",
    tag="Authentication",
    examples=[
        OpenApiExample(
            "Register request",
            value={"email": "new@example.com", "username": "newuser", "password": "StrongPass123!", "password2": "StrongPass123!"},
            request_only=True,
        ),
        OpenApiExample(
            "Register response",
            value={"user": {"id": 2, "email": "new@example.com", "username": "newuser", "roles": ["user"]}, "verification_token": "..."},
            response_only=True,
        ),
    ],
)
class RegisterView(generics.CreateAPIView):
    queryset = User.objects.all()
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"
    serializer_class = RegisterSerializer

    def create(self, request, *args, **kwargs):
        if not _registration_enabled():
            return Response({"detail": "Registration is disabled."}, status=403)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        token = _issue_verification(user)
        data = {"user": UserSerializer(user).data}
        if settings.EXPOSE_AUTH_TOKENS:
            data["verification_token"] = token
        return Response(data, status=status.HTTP_201_CREATED)


@doc(
    "Login and get JWT tokens",
    access="Public. Use the returned `access` token with the Swagger **Authorize** button.",
    tag="Authentication",
    examples=[
        OpenApiExample("Login request", value={"email": "admin@example.com", "password": "StrongPass123!"}, request_only=True),
        OpenApiExample("Login response", value={"access": "eyJ...", "refresh": "eyJ..."}, response_only=True),
    ],
)
class CustomTokenView(TokenObtainPairView):
    serializer_class = CustomTokenSerializer
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"


@doc(
    "Refresh an access token",
    access="Public. Send the `refresh` token. Tokens rotate and the old refresh token is blacklisted.",
    tag="Authentication",
    examples=[
        OpenApiExample("Refresh request", value={"refresh": "eyJ..."}, request_only=True),
        OpenApiExample("Refresh response", value={"access": "eyJ...", "refresh": "eyJ..."}, response_only=True),
    ],
)
class TaggedTokenRefreshView(TokenRefreshView):
    pass


@doc(
    "Get or update my profile",
    access="Any authenticated user (own profile only).",
    tag="Users",
)
class ProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = UserSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_object(self):
        return self.request.user

    def update(self, request, *args, **kwargs):
        serializer = ProfileUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(UserSerializer(request.user).data)


@doc("Verify email address", access="Public. Requires the token from the verification email.", tag="Authentication")
class VerifyEmailView(generics.GenericAPIView):
    serializer_class = VerifyEmailSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    def post(self, request):
        token = request.data.get("token")
        if not token:
            return Response({"detail": "Token is required."}, status=400)
        t = EmailVerificationToken.objects.filter(token=token, used=False).first()
        if not t:
            return Response({"detail": "Invalid token."}, status=400)
        if t.expires_at < timezone.now():
            return Response({"detail": "Token expired."}, status=400)
        t.used = True
        t.save(update_fields=["used"])
        t.user.is_email_verified = True
        t.user.save(update_fields=["is_email_verified"])
        return Response({"detail": "Email verified."})


@doc("Resend verification email", access="Any authenticated user.", tag="Authentication")
class ResendVerificationView(generics.GenericAPIView):
    serializer_class = EmptySerializer
    permission_classes = (permissions.IsAuthenticated,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    def post(self, request):
        if request.user.is_email_verified:
            return Response({"detail": "Email already verified."})
        token = _issue_verification(request.user)
        data = {"detail": "Verification email sent."}
        if settings.EXPOSE_AUTH_TOKENS:
            data["verification_token"] = token
        return Response(data)


@doc("Request password reset", access="Public. Always returns the same response to avoid account enumeration.", tag="Authentication")
class ForgotPasswordView(generics.GenericAPIView):
    serializer_class = ForgotPasswordSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        user = User.objects.filter(email__iexact=email).first() if email else None
        reset_token = None
        if user and not user.is_blocked:
            token = secrets.token_urlsafe(32)
            PasswordResetToken.objects.create(
                user=user, token=token, expires_at=timezone.now() + timedelta(hours=2)
            )
            link = frontend_link(f"/reset-password?token={token}")
            send_email(
                "Reset your password",
                f"Hello {user.username},\n\nReset your password: {link}\n\nThis link expires in 2 hours.",
                user.email,
            )
            if settings.EXPOSE_AUTH_TOKENS:
                reset_token = token
        data = {"detail": "If the email exists, a password reset link has been sent."}
        if reset_token:
            data["reset_token"] = reset_token
        return Response(data)


@doc("Reset password with token", access="Public. Requires the token from the reset email.", tag="Authentication")
class ResetPasswordView(generics.GenericAPIView):
    serializer_class = ResetPasswordSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    def post(self, request):
        token = request.data.get("token")
        password = request.data.get("password") or request.data.get("new_password")
        if not token or not password:
            return Response({"detail": "Token and password are required."}, status=400)
        t = PasswordResetToken.objects.filter(token=token, used=False).first()
        if not t:
            return Response({"detail": "Invalid token."}, status=400)
        if t.expires_at < timezone.now():
            return Response({"detail": "Token expired."}, status=400)
        try:
            validate_password(password, t.user)
        except Exception as exc:
            return Response({"password": list(exc.messages)}, status=400)
        t.user.set_password(password)
        t.user.save()
        t.used = True
        t.save(update_fields=["used"])
        return Response({"detail": "Password reset successful."})


@doc("Change my password", access="Any authenticated user.", tag="Authentication")
class ChangePasswordView(generics.GenericAPIView):
    serializer_class = ChangePasswordSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not request.user.check_password(serializer.validated_data["old_password"]):
            raise ValidationError({"old_password": "Current password is incorrect."})
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save()
        return Response({"detail": "Password changed."})


@doc("Logout (blacklist refresh token)", access="Any authenticated user.", tag="Authentication")
class LogoutView(generics.GenericAPIView):
    serializer_class = LogoutSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def post(self, request):
        try:
            refresh = request.data.get("refresh")
            if refresh:
                RefreshToken(refresh).blacklist()
        except Exception:
            pass
        return Response({"detail": "Logged out."})


@doc("Login with Google ID token", access="Public. Requires `GOOGLE_CLIENT_ID`.", tag="Authentication")
class GoogleLoginView(generics.GenericAPIView):
    serializer_class = GoogleLoginSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    def post(self, request):
        credential = request.data.get("credential") or request.data.get("id_token")
        if not credential:
            return Response({"detail": "credential is required."}, status=400)
        if not settings.GOOGLE_CLIENT_ID:
            return Response({"detail": "Google login is not configured."}, status=400)
        try:
            resp = http_requests.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": credential},
                timeout=10,
            )
            info = resp.json()
            if resp.status_code != 200:
                return Response({"detail": "Invalid Google token."}, status=400)
            if info.get("aud") != settings.GOOGLE_CLIENT_ID:
                return Response({"detail": "Google token audience mismatch."}, status=400)
            if str(info.get("email_verified", "")).lower() not in ("true", "1"):
                return Response({"detail": "Google email is not verified."}, status=400)
        except Exception:
            logger.exception("Google token verification failed")
            return Response({"detail": "Could not verify Google token."}, status=400)
        email = (info.get("email") or "").lower()
        if not email:
            return Response({"detail": "No email in Google token."}, status=400)
        user = User.objects.filter(email__iexact=email).first()
        created = False
        if not user:
            user = User.objects.create(
                email=email,
                username=email.split("@")[0],
                first_name=info.get("given_name", ""),
                last_name=info.get("family_name", ""),
                is_email_verified=True,
                is_active=True,
            )
            user.set_unusable_password()
            user.save()
            UserProfile.objects.get_or_create(user=user)
            role, _ = Role.objects.get_or_create(name=Role.USER, defaults={"is_system": True})
            user.roles.add(role)
            created = True
        if user.is_blocked:
            return Response({"detail": "Your account has been blocked."}, status=403)
        if not user.is_email_verified:
            user.is_email_verified = True
            user.save(update_fields=["is_email_verified"])
        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": UserSerializer(user).data,
                "created": created,
            }
        )


@extend_schema_view(
    list=doc(
        "List users",
        access="Requires `users.view`. Supports `search` (email, username, first/last name), filters `is_blocked`, `is_active`, `is_email_verified`, `roles__name`, ordering and pagination.",
        tag="Users",
    ),
    retrieve=doc("Get user details", access="Requires `users.view`.", tag="Users"),
    create=doc(
        "Create user (admin)",
        access="Requires `users.manage`. Only a super admin can assign the `super_admin` role. Passwords are hashed with Django's password hasher.",
        tag="Users",
        examples=[
            OpenApiExample(
                "Create user request",
                value={
                    "email": "staff@example.com", "username": "staff", "password": "StrongPass123!",
                    "first_name": "Staff", "last_name": "Member", "roles": ["support"],
                    "is_email_verified": True, "is_active": True,
                },
                request_only=True,
            ),
        ],
    ),
    update=doc("Replace a user (admin)", access="Requires `users.manage`. Protected super admins cannot be modified.", tag="Users"),
    partial_update=doc("Update a user (admin)", access="Requires `users.manage`. Supports optional `password` reset and `roles`. Cannot change own roles.", tag="Users"),
    destroy=doc("Delete a user (admin)", access="Requires `users.manage`. Super admins, self and (for non-super-admins) admin users are protected.", tag="Users"),
)
class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all().order_by("-date_joined")
    serializer_class = UserSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    permission_map = {
        "list": "users.view",
        "retrieve": "users.view",
        "create": "users.manage",
        "update": "users.manage",
        "partial_update": "users.manage",
        "destroy": "users.manage",
        "block": "users.manage",
        "unblock": "users.manage",
        "change_role": "roles.manage",
        "grant_plan": "subscriptions.manage",
        "stats": "users.view",
        "overview": "users.view",
    }
    filterset_fields = ("is_blocked", "is_email_verified", "is_active", "roles__name")
    search_fields = ("email", "username", "first_name", "last_name")
    ordering_fields = ("date_joined", "email", "last_login")

    def get_serializer_class(self):
        if self.action == "create":
            return AdminUserCreateSerializer
        if self.action in ("update", "partial_update"):
            return AdminUserUpdateSerializer
        return UserSerializer

    def _is_protected(self, target):
        return bool(target.is_superuser or target.roles.filter(name=Role.SUPER_ADMIN).exists())

    def _protect_target(self, request, target, allow_self=False):
        if self._is_protected(target):
            raise PermissionDenied("Cannot modify a super admin.")
        if target == request.user and not allow_self:
            raise PermissionDenied("Cannot perform this action on yourself.")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        log_action(
            request, "user.create", "user", user.id,
            new_value={"email": user.email, "roles": list(user.roles.values_list("name", flat=True))},
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        target = self.get_object()
        if self._is_protected(target) and not is_super_admin_user(request.user):
            raise PermissionDenied("Cannot modify a super admin.")
        if self._is_protected(target) and target != request.user:
            raise PermissionDenied("Cannot modify a super admin.")
        partial = kwargs.pop("partial", False)
        serializer = self.get_serializer(target, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        old = {
            "email": target.email,
            "username": target.username,
            "is_active": target.is_active,
            "is_blocked": target.is_blocked,
            "roles": list(target.roles.values_list("name", flat=True)),
        }
        user = serializer.save()
        log_action(
            request, "user.update", "user", user.id, old_value=old,
            new_value={
                "email": user.email,
                "username": user.username,
                "is_active": user.is_active,
                "is_blocked": user.is_blocked,
                "roles": list(user.roles.values_list("name", flat=True)),
            },
        )
        return Response(UserSerializer(user).data)

    @doc("Block a user", access="Requires `users.manage`. Super admins and self are protected.", tag="Users")
    @action(detail=True, methods=["post"])
    def block(self, request, pk=None):
        user = self.get_object()
        self._protect_target(request, user)
        user.is_blocked = True
        user.save(update_fields=["is_blocked"])
        log_action(request, "user.block", "user", user.id, new_value={"is_blocked": True})
        return Response({"detail": "User blocked."})

    @doc("Unblock a user", access="Requires `users.manage`. Super admins and self are protected.", tag="Users")
    @action(detail=True, methods=["post"])
    def unblock(self, request, pk=None):
        user = self.get_object()
        self._protect_target(request, user)
        user.is_blocked = False
        user.save(update_fields=["is_blocked"])
        log_action(request, "user.unblock", "user", user.id, new_value={"is_blocked": False})
        return Response({"detail": "User unblocked."})

    @doc(
        "Change a user role",
        access="Requires `roles.manage` and a super admin account (server-enforced). Cannot change own role or remove the last super admin.",
        tag="Users",
        examples=[OpenApiExample("Change role request", value={"role": "support"}, request_only=True)],
    )
    @action(detail=True, methods=["post"])
    def change_role(self, request, pk=None):
        if not is_super_admin_user(request.user):
            raise PermissionDenied("Only super admins can change roles.")
        user = self.get_object()
        if user == request.user:
            raise PermissionDenied("Cannot change your own role.")
        role_name = (request.data.get("role") or "").strip().lower().replace(" ", "_").replace("-", "_")
        role = Role.objects.filter(name=role_name).first()
        if not role:
            return Response({"detail": "Role not found."}, status=400)
        if self._is_protected(user) and role.name != Role.SUPER_ADMIN:
            remaining = User.objects.filter(roles__name=Role.SUPER_ADMIN).exclude(id=user.id).distinct().count()
            if remaining == 0:
                return Response({"detail": "Cannot remove the last super admin."}, status=400)
        old = list(user.roles.values_list("name", flat=True))
        user.roles.set([role])
        log_action(request, "user.change_role", "user", user.id, old_value={"roles": old}, new_value={"roles": [role.name]})
        return Response(UserSerializer(user).data)

    @doc(
        "User overview (admin)",
        access="Requires `users.view`. Returns subscriptions, projects, payments and API key metadata. Secrets are never included.",
        tag="Users",
    )
    @action(detail=True, methods=["get"])
    def overview(self, request, pk=None):
        """Admin detail: subscription history, projects, payments and API key metadata (no secrets)."""
        from apps.payments.serializers import PaymentRequestSerializer
        from apps.projects.serializers import ProjectSerializer
        from apps.subscriptions.serializers import SubscriptionSerializer

        user = self.get_object()
        subscriptions = SubscriptionSerializer(
            user.subscriptions.select_related("plan").order_by("-created_at")[:20], many=True
        ).data
        projects = ProjectSerializer(
            user.projects.order_by("-created_at")[:20], many=True
        ).data
        payments = PaymentRequestSerializer(
            user.payments.select_related("plan", "reviewed_by").order_by("-created_at")[:20], many=True
        ).data
        api_keys = [
            {
                "id": k.id,
                "provider": k.provider.name,
                "provider_slug": k.provider.slug,
                "label": k.label,
                "key_hint": k.key_hint,
                "status": k.status,
                "selected_model": k.selected_model.model_id if k.selected_model else None,
                "last_checked": k.last_checked,
                "created_at": k.created_at,
            }
            for k in user.api_keys.select_related("provider", "selected_model").order_by("-created_at")
        ]
        return Response(
            {
                "user": UserSerializer(user).data,
                "subscriptions": subscriptions,
                "projects": projects,
                "payments": payments,
                "api_keys": api_keys,
            }
        )

    @doc(
        "Grant a plan to a user",
        access="Requires `subscriptions.manage`.",
        tag="Subscriptions",
        examples=[OpenApiExample("Grant plan request", value={"plan_id": 2, "duration_days": 30}, request_only=True)],
    )
    @action(detail=True, methods=["post"])
    def grant_plan(self, request, pk=None):
        from apps.notifications.models import Notification
        from apps.subscriptions.models import Plan, Subscription

        user = self.get_object()
        plan_id = request.data.get("plan_id")
        plan = Plan.objects.filter(id=plan_id).first()
        if not plan:
            return Response({"detail": "Plan not found."}, status=400)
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
            user=user, type="subscription", title="Subscription granted",
            message=f"Plan {plan.name} granted for {duration} days.",
        )
        log_action(request, "subscription.grant", "subscription", sub.id, new_value={"user_id": user.id, "plan": plan.slug})
        return Response({"subscription_id": sub.id})

    @doc("User statistics", access="Requires `users.view`.", tag="Users")
    @action(detail=False, methods=["get"])
    def stats(self, request):
        return Response({
            "total": User.objects.count(),
            "blocked": User.objects.filter(is_blocked=True).count(),
            "verified": User.objects.filter(is_email_verified=True).count(),
            "by_role": list(
                Role.objects.annotate(users_count=Count("users")).values("name", "users_count")
            ),
        })

    def destroy(self, request, *args, **kwargs):
        target = self.get_object()
        if self._is_protected(target) or target == request.user:
            raise PermissionDenied("Cannot delete this user.")
        if target.roles.filter(name=Role.ADMIN).exists() and not is_super_admin_user(request.user):
            raise PermissionDenied("Only a super admin can delete an admin user.")
        target_id = target.id
        target_email = target.email
        target.delete()
        log_action(request, "user.delete", "user", target_id, old_value={"email": target_email})
        return Response(status=204)


@extend_schema_view(
    list=doc("List roles", access="Requires `roles.view`. Supports `search` on name/description and pagination.", tag="Roles & Permissions"),
    retrieve=doc("Get role details with assigned users and permissions", access="Requires `roles.view`.", tag="Roles & Permissions"),
    create=doc(
        "Create a role",
        access="Requires `roles.manage`. Custom role names are free-form (lowercase letters, digits, underscores; 2-50 chars). Non-super-admins cannot grant permissions they do not hold.",
        tag="Roles & Permissions",
        examples=[
            OpenApiExample(
                "Create role request",
                value={"name": "content_manager", "description": "Manages plans and providers", "permissions": ["plans.manage", "providers.manage"]},
                request_only=True,
            ),
        ],
    ),
    update=doc("Replace a role", access="Requires `roles.manage`. System role names and the super_admin permission set are protected.", tag="Roles & Permissions"),
    partial_update=doc("Update a role (name, description, permissions)", access="Requires `roles.manage`. Send `permissions` as a list of permission codes.", tag="Roles & Permissions"),
    destroy=doc("Delete a custom role", access="Requires `roles.manage`. System roles cannot be deleted.", tag="Roles & Permissions"),
)
class RoleViewSet(viewsets.ModelViewSet):
    queryset = Role.objects.prefetch_related("permissions", "users").order_by("name")
    serializer_class = RoleSerializer
    permission_classes = (permissions.IsAuthenticated, RBACPermission)
    filterset_fields = ("is_system",)
    search_fields = ("name", "description")
    ordering_fields = ("name",)
    permission_map = {
        "list": "roles.view",
        "retrieve": "roles.view",
        "create": "roles.manage",
        "update": "roles.manage",
        "partial_update": "roles.manage",
        "destroy": "roles.manage",
    }

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [permissions.IsAuthenticated(), HasPermission("roles.view")()]
        return [permissions.IsAuthenticated(), RBACPermission()]

    def perform_create(self, serializer):
        role = serializer.save(is_system=False)
        log_action(self.request, "role.create", "role", role.id, new_value={"name": role.name})

    def perform_update(self, serializer):
        role = serializer.save()
        log_action(
            self.request, "role.update", "role", role.id,
            new_value={
                "name": role.name,
                "description": role.description,
                "permissions": list(role.permissions.values_list("codename", flat=True)),
            },
        )

    def destroy(self, request, *args, **kwargs):
        role = self.get_object()
        if role.is_system:
            return Response({"detail": "System roles cannot be deleted."}, status=400)
        role_id = role.id
        role_name = role.name
        role.delete()
        log_action(request, "role.delete", "role", role_id, old_value={"name": role_name})
        return Response(status=204)


@doc("List all permission codes", access="Requires `roles.view`. Used to build role permission editors.", tag="Roles & Permissions")
class PermissionViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    queryset = Permission.objects.all().order_by("codename")
    serializer_class = PermissionSerializer
    permission_classes = (permissions.IsAuthenticated, IsAdmin)
    pagination_class = None

    def get_permissions(self):
        return [permissions.IsAuthenticated(), HasPermission("roles.view")()]


@doc("Get Google login configuration", access="Public. Returns the public client ID and flags only.", tag="Authentication")
class GoogleConfigView(generics.GenericAPIView):
    serializer_class = GoogleConfigSerializer
    permission_classes = (permissions.AllowAny,)

    def get(self, request):
        return Response({
            "google_client_id": settings.GOOGLE_CLIENT_ID,
            "google_enabled": bool(settings.GOOGLE_CLIENT_ID),
            "expose_auth_tokens": settings.EXPOSE_AUTH_TOKENS,
        })
