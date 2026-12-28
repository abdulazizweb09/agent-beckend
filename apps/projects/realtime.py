import uuid

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer


def send_project_event(project_id, event_type, data=None):
    event_id = uuid.uuid4().hex
    payload = {
        "event": event_type,
        "project_id": project_id,
        "event_id": event_id,
        **(data or {}),
    }
    # Persist events for recovery and ordering.
    try:
        from .models import ProjectEvent

        ProjectEvent.objects.create(
            project_id=project_id, event_id=event_id, event_type=event_type, data=payload
        )
    except Exception:
        pass
    layer = get_channel_layer()
    if layer is None:
        return
    try:
        async_to_sync(layer.group_send)(
            f"project_{project_id}", {"type": "project_event", "data": payload}
        )
    except Exception:
        pass
