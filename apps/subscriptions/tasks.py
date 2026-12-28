from celery import shared_task
from django.utils import timezone


@shared_task
def expire_subscriptions():
    """Mark expired active subscriptions as expired and notify users."""
    from apps.notifications.models import Notification
    from .models import Subscription

    now = timezone.now()
    qs = Subscription.objects.filter(status="active", expires_at__isnull=False, expires_at__lte=now)
    count = 0
    for sub in qs.select_related("user", "plan"):
        sub.status = "expired"
        sub.save(update_fields=["status"])
        Notification.objects.create(
            user=sub.user,
            type="subscription",
            title="Subscription expired",
            message=f"Your {sub.plan.name} subscription has expired.",
        )
        count += 1
    return count
