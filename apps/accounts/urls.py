from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    ChangePasswordView,
    CustomTokenView,
    ForgotPasswordView,
    GoogleConfigView,
    GoogleLoginView,
    LogoutView,
    PermissionViewSet,
    ProfileView,
    RegisterView,
    ResendVerificationView,
    ResetPasswordView,
    RoleViewSet,
    UserViewSet,
    VerifyEmailView,
)

router = DefaultRouter()
router.register("users", UserViewSet, basename="user")
router.register("roles", RoleViewSet, basename="role")
router.register("permissions", PermissionViewSet, basename="permission")

urlpatterns = [
    path("register/", RegisterView.as_view(), name="register"),
    path("login/", CustomTokenView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("change-password/", ChangePasswordView.as_view(), name="change-password"),
    path("verify-email/", VerifyEmailView.as_view(), name="verify-email"),
    path("verify-email/resend/", ResendVerificationView.as_view(), name="resend-verification"),
    path("forgot-password/", ForgotPasswordView.as_view(), name="forgot-password"),
    path("reset-password/", ResetPasswordView.as_view(), name="reset-password"),
    path("google/", GoogleLoginView.as_view(), name="google-login"),
    path("google/config/", GoogleConfigView.as_view(), name="google-config"),
] + router.urls
