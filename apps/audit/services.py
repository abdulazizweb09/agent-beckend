from .models import AuditLog


def _safe(value):
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def log_action(request, action: str, target_type: str = "", target_id="", old_value=None, new_value=None):
    ip = None
    if request is not None:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
        ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")
    try:
        return AuditLog.objects.create(
            actor=getattr(request, "user", None) if request and getattr(request.user, "is_authenticated", False) else None,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else "",
            old_value=_safe(old_value or {}),
            new_value=_safe(new_value or {}),
            ip_address=ip,
        )
    except Exception:
        return None
