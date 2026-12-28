import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer


@database_sync_to_async
def can_access_project(user, project_id):
    from .models import Project

    project = Project.objects.filter(id=project_id).first()
    if not project:
        return False
    if project.user_id == user.id:
        return True
    if user.is_superuser:
        return True
    return user.roles.filter(name__in=["super_admin", "admin", "moderator"]).exists()


class ProjectConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.project_id = self.scope["url_route"]["kwargs"]["project_id"]
        self.group_name = f"project_{self.project_id}"
        user = self.scope.get("user")
        if not user or user.is_anonymous:
            await self.close(code=4401)
            return
        if not await can_access_project(user, self.project_id):
            await self.close(code=4403)
            return
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send(text_data=json.dumps({"event": "connected", "project_id": int(self.project_id)}))

    async def disconnect(self, close_code):
        if getattr(self, "group_name", None):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data):
        # Client can send {"event_id": "..."} to read missed events.
        try:
            payload = json.loads(text_data or "{}")
        except Exception:
            return
        last_event = payload.get("last_event_id")
        if last_event:
            events = await self.get_events_after(last_event)
            for ev in events:
                await self.send(text_data=json.dumps(ev))

    @database_sync_to_async
    def get_events_after(self, event_id):
        from .models import ProjectEvent

        ev = ProjectEvent.objects.filter(event_id=event_id).first()
        if not ev:
            return []
        qs = ProjectEvent.objects.filter(project_id=ev.project_id, created_at__gt=ev.created_at).order_by("created_at")[:100]
        return [e.data for e in qs]

    async def project_event(self, event):
        await self.send(text_data=json.dumps(event["data"]))
