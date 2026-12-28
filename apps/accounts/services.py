import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def send_email(subject: str, message: str, recipient: str) -> bool:
    """Send an email. Never raises: failures are logged so auth flows still respond."""
    try:
        send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=False)
        return True
    except Exception:
        logger.exception("Failed to send email to %s", recipient)
        return False


def frontend_link(path: str) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/{path.lstrip('/')}"


def ensure_free_subscription(user):
    """Give a new user the active Free plan when one exists (admin-managed)."""
    try:
        from datetime import timedelta

        from django.utils import timezone

        from apps.subscriptions.models import Plan, Subscription

        if user.subscriptions.filter(status="active").exists():
            return None
        plan = Plan.objects.filter(slug="free", is_active=True).first()
        if not plan:
            return None
        return Subscription.objects.create(
            user=user,
            plan=plan,
            plan_snapshot={
                "name": plan.name,
                "slug": plan.slug,
                "price": str(plan.price),
                "currency": plan.currency,
                "duration_days": plan.duration_days,
                "project_credits": plan.project_credits,
                "active_projects_limit": plan.active_projects_limit,
                "features": plan.features,
            },
            status="active",
            started_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=plan.duration_days),
            project_credits_remaining=plan.project_credits,
            active_projects_used=0,
        )
    except Exception:
        return None
