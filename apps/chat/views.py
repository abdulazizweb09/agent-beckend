from django.db.models import Q
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.ai_providers.services import get_client_for_key
from apps.api_docs import doc
from apps.audit.services import log_action
from drf_spectacular.utils import OpenApiExample, extend_schema_view

from .models import Chat, ChatMessage
from .serializers import ChatDetailSerializer, ChatMessageSerializer, ChatSerializer
from .services import build_chat_context, get_user_key, normalize_messages, stream_chat_response


@extend_schema_view(
    list=doc("List chats", access="Own chats. `chats.view_all` sees all chats. Supports `q`/`search`, `is_archived`, ordering and pagination.", tag="Chat"),
    retrieve=doc("Get chat with messages", access="Owner or `chats.view_all`.", tag="Chat"),
    create=doc("Create chat", access="Any authenticated user.", tag="Chat", examples=[OpenApiExample("Create chat", value={"title": "New Chat"}, request_only=True)]),
    update=doc("Update chat", access="Owner only.", tag="Chat"),
    partial_update=doc("Update chat title", access="Owner only.", tag="Chat"),
    destroy=doc("Delete chat", access="Owner only. Linked projects keep working.", tag="Chat"),
)
class ChatViewSet(viewsets.ModelViewSet):
    serializer_class = ChatSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("is_archived",)
    search_fields = ("title",)
    ordering_fields = ("updated_at", "created_at", "title")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Chat.objects.none()
        user = self.request.user
        qs = Chat.objects.select_related("user")
        if (user.is_superuser or user.has_perm_code("chats.view_all")) and self.action in (
            "list", "retrieve", "messages"
        ):
            return qs.all()
        if (user.is_superuser or user.has_perm_code("chats.manage")) and self.action in (
            "archive", "unarchive", "remove"
        ):
            return qs.all()
        return qs.filter(user=user)

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ChatDetailSerializer
        return ChatSerializer

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        search = request.query_params.get("q") or request.query_params.get("search")
        if search:
            qs = qs.filter(Q(title__icontains=search) | Q(messages__content__icontains=search)).distinct()
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        return Response(ChatDetailSerializer(instance).data)

    @doc("Get paginated chat messages", access="Owner or `chats.view_all`. Query: `page`, `page_size` (max 500).", tag="Chat")
    @action(detail=True, methods=["get"])
    def messages(self, request, pk=None):
        chat = self.get_object()
        qs = chat.messages.order_by("created_at")
        try:
            page = max(int(request.query_params.get("page", 1)), 1)
        except ValueError:
            page = 1
        try:
            page_size = min(max(int(request.query_params.get("page_size", 100)), 1), 500)
        except ValueError:
            page_size = 100
        total = qs.count()
        start = (page - 1) * page_size
        items = qs[start : start + page_size]
        return Response(
            {
                "count": total,
                "page": page,
                "page_size": page_size,
                "has_next": start + page_size < total,
                "results": ChatMessageSerializer(items, many=True).data,
            }
        )

    @doc("Send a chat message", access="Owner only. Body: `{\"content\": \"...\", \"stream\": false}`. Use the `stream` endpoint for Server-Sent Events.", tag="Chat")
    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        chat = self.get_object()
        content = (request.data.get("content") or "").strip()
        if not content:
            return Response({"detail": "content is required."}, status=400)
        if request.data.get("stream"):
            return stream_chat_response(request, chat)
        ChatMessage.objects.create(chat=chat, role="user", content=content)
        if chat.title in ("New Chat", "", None):
            chat.title = content[:60]
        chat.updated_at = timezone.now()
        chat.save(update_fields=["title", "updated_at"])

        key = get_user_key(request.user)
        if not key:
            msg = ChatMessage.objects.create(
                chat=chat, role="assistant", content="No valid AI API key. Add and validate one in API Keys."
            )
            return Response(ChatMessageSerializer(msg).data)
        client = get_client_for_key(key)
        model = key.selected_model.model_id if key.selected_model else ""
        try:
            reply = client.chat(build_chat_context(chat), model=model, max_tokens=3000)
        except Exception as exc:
            reply = f"Error: {exc}"
        msg = ChatMessage.objects.create(chat=chat, role="assistant", content=reply)
        chat.updated_at = timezone.now()
        chat.save(update_fields=["updated_at"])
        return Response(ChatMessageSerializer(msg).data)

    @doc("Stream a chat reply (SSE)", access="Owner only. POST `{\"content\": \"...\"}` and read `text/event-stream` events: `delta`, `error`, `done`. Stopping the client saves the partial reply.", tag="Chat")
    @action(detail=True, methods=["post"])
    def stream(self, request, pk=None):
        chat = self.get_object()
        return stream_chat_response(request, chat)

    @doc("Regenerate the last assistant reply", access="Owner only.", tag="Chat")
    @action(detail=True, methods=["post"])
    def regenerate(self, request, pk=None):
        chat = self.get_object()
        last_user = chat.messages.filter(role="user").order_by("-created_at").first()
        if not last_user:
            return Response({"detail": "No user message to regenerate from."}, status=400)
        last_assistant = chat.messages.filter(role="assistant").order_by("-created_at").first()
        if last_assistant and last_assistant.created_at >= last_user.created_at:
            last_assistant.delete()
        key = get_user_key(request.user)
        if not key:
            return Response({"detail": "No valid AI API key."}, status=400)
        client = get_client_for_key(key)
        model = key.selected_model.model_id if key.selected_model else ""
        try:
            reply = client.chat(build_chat_context(chat), model=model, max_tokens=3000)
        except Exception as exc:
            return Response({"detail": f"Generation failed: {exc}"}, status=502)
        msg = ChatMessage.objects.create(chat=chat, role="assistant", content=reply)
        chat.updated_at = timezone.now()
        chat.save(update_fields=["updated_at"])
        return Response(ChatMessageSerializer(msg).data)

    @doc("Rename a chat", access="Owner only. Body: `{\"title\": \"...\"}`.", tag="Chat")
    @action(detail=True, methods=["post"])
    def rename(self, request, pk=None):
        chat = self.get_object()
        title = (request.data.get("title") or "").strip()
        if not title:
            return Response({"detail": "title is required."}, status=400)
        chat.title = title[:255]
        chat.save(update_fields=["title", "updated_at"])
        return Response(ChatSerializer(chat).data)

    @doc("Archive a chat", access="Owner or `chats.manage`. Body: `{\"archived\": true}`.", tag="Chat")
    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None):
        chat = self.get_object()
        chat.is_archived = bool(request.data.get("archived", True))
        chat.save(update_fields=["is_archived", "updated_at"])
        log_action(request, "chat.archive", "chat", chat.id, new_value={"is_archived": chat.is_archived})
        return Response(ChatSerializer(chat).data)

    @doc("Unarchive a chat", access="Owner or `chats.manage`.", tag="Chat")
    @action(detail=True, methods=["post"])
    def unarchive(self, request, pk=None):
        chat = self.get_object()
        chat.is_archived = False
        chat.save(update_fields=["is_archived", "updated_at"])
        log_action(request, "chat.unarchive", "chat", chat.id, new_value={"is_archived": False})
        return Response(ChatSerializer(chat).data)

    @doc("Delete a chat", access="Owner or `chats.manage`.", tag="Chat")
    @action(detail=True, methods=["delete"])
    def remove(self, request, pk=None):
        chat = self.get_object()
        # Projects linked to this chat keep working: FK uses SET_NULL.
        chat_id = chat.id
        chat.delete()
        log_action(request, "chat.delete", "chat", chat_id)
        return Response(status=204)

    @doc("Create a project from this chat", access="Owner only. Uses the last user message or `prompt`. Enforces plan credits and allowed provider/model.", tag="Chat")
    @action(detail=True, methods=["post"])
    def start_project(self, request, pk=None):
        from apps.projects.services import create_project_for_user

        chat = self.get_object()
        last_user = chat.messages.filter(role="user").order_by("-created_at").first()
        prompt = (request.data.get("prompt") or (last_user.content if last_user else "")).strip()
        if not prompt:
            return Response({"detail": "No prompt available in this chat."}, status=400)
        key = get_user_key(request.user)
        if not key:
            return Response({"detail": "Add and validate an AI API key first."}, status=400)
        model = key.selected_model
        if not model:
            return Response({"detail": "Select a model for your API key first."}, status=400)
        try:
            project = create_project_for_user(
                request.user, prompt, key=key, model=model, chat=chat, title=prompt[:60]
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        project_tasks = __import__("apps.projects.tasks", fromlist=["run_project_task"])
        project_tasks.run_project_task.delay(project.id)
        return Response({"project_id": project.id})
