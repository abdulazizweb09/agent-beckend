from django.utils import timezone

from .models import Subscription


def active_subscription_for(user):
    """Return the user's current active subscription, expiring it when needed."""
    if not user or not getattr(user, "is_authenticated", False):
        return None
    now = timezone.now()
    qs = Subscription.objects.filter(user=user, status="active").select_related("plan").order_by("-created_at")
    sub = qs.first()
    if sub and sub.expires_at and sub.expires_at <= now:
        sub.status = "expired"
        sub.save(update_fields=["status", "updated_at"])
        sub = qs.first()
    return sub


def enforce_plan_access(sub, provider_id=None, model_id=None):
    """Raise ValueError when the plan does not allow the provider or model.

    A plan with no available providers is unrestricted. A plan with no available
    models allows every model of its allowed providers.
    """
    if not sub:
        return
    plan = sub.plan
    if provider_id and plan.available_providers.exists():
        if not plan.available_providers.filter(id=provider_id).exists():
            raise ValueError("Your current plan does not include the selected AI provider. Upgrade your plan.")
    if model_id and plan.available_models.exists():
        if not plan.available_models.filter(id=model_id).exists():
            raise ValueError("Your current plan does not include the selected AI model. Upgrade your plan.")
