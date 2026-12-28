import json
import logging

from django.db.models import F
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.response import Response

logger = logging.getLogger(__name__)


def normalize_messages(messages):
    """Merge consecutive roles and make sure the conversation ends with a user message."""
    out = []
    for m in messages:
        role = m["role"]
        if role not in ("user", "assistant"):
            role = "user"
        content = m.get("content") or ""
        if not content.strip():
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + content
        else:
            out.append({"role": role, "content": content})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def build_chat_context(chat, max_chars: int = 12000):
    """Return provider messages using the newest messages within a char budget.

    Older messages are folded into chat.summary so large histories stay usable.
    """
    history = list(chat.messages.order_by("created_at").values("role", "content"))
    selected = []
    used = 0
    cutoff = len(history)
    for idx in range(len(history) - 1, -1, -1):
        m = history[idx]
        c = m["content"] or ""
        if used + len(c) > max_chars and selected:
            cutoff = idx + 1
            break
        selected.append({"role": m["role"], "content": c})
        used += len(c)
        cutoff = idx
    selected.reverse()
    older = history[:cutoff]
    summary = chat.summary or ""
    if older:
        lines = []
        for m in older[-40:]:
            lines.append(f"{m['role']}: {(m['content'] or '')[:180]}")
        summary = "Earlier conversation summary:\n" + "\n".join(lines)
        if chat.summary != summary:
            chat.summary = summary
            chat.save(update_fields=["summary"])
    messages = normalize_messages(selected)
    system = "You are a helpful, precise AI assistant. Use markdown and code blocks when useful."
    if summary:
        system += "\n\n" + summary
    return [{"role": "system", "content": system}] + messages


def get_user_key(user):
    return (
        user.api_keys.filter(status="valid")
        .select_related("provider", "selected_model")
        .order_by(F("selected_model_id").desc(nulls_last=True), "-created_at")
        .first()
    )


def stream_chat_response(request, chat):
    """SSE streaming response for the chat send action."""
    content = (request.data.get("content") or "").strip()
    if not content:
        from rest_framework.exceptions import ValidationError

        raise ValidationError({"content": "Message content is required."})
    ChatMessage = chat.messages.model
    ChatMessage.objects.create(chat=chat, role="user", content=content)
    if chat.title in ("New Chat", "", None):
        chat.title = content[:60]
    chat.updated_at = timezone.now()
    chat.save(update_fields=["title", "updated_at"])

    key = get_user_key(request.user)
    if not key:
        reply = "No valid AI API key is configured. Add and validate a key in API Keys."
        msg = ChatMessage.objects.create(chat=chat, role="assistant", content=reply)
        return Response({"detail": reply, "message": ChatMessageSerializer(msg).data})

    from apps.ai_providers.services import get_client_for_key

    client = get_client_for_key(key)
    model = key.selected_model.model_id if key.selected_model else ""
    messages = build_chat_context(chat)

    def event_stream():
        full = []
        saved = False

        def save_reply(text: str):
            nonlocal saved
            if saved:
                return None
            saved = True
            message = ChatMessage.objects.create(chat=chat, role="assistant", content=text)
            chat.updated_at = timezone.now()
            chat.save(update_fields=["updated_at"])
            return message

        try:
            try:
                for chunk in client.stream_chat(messages, model=model, max_tokens=3000):
                    full.append(chunk)
                    yield f"data: {json.dumps({'type': 'delta', 'content': chunk})}\n\n"
            except Exception as exc:
                logger.exception("Chat streaming failed")
                yield f"data: {json.dumps({'type': 'error', 'detail': str(exc)})}\n\n"
            reply = "".join(full).strip()
            if not reply:
                reply = "The AI provider returned an empty response."
                yield f"data: {json.dumps({'type': 'delta', 'content': reply})}\n\n"
            msg = save_reply(reply)
            yield f"data: {json.dumps({'type': 'done', 'message_id': msg.id if msg else None, 'content': reply})}\n\n"
        except GeneratorExit:
            # Client stopped generation: persist the partial answer.
            partial = "".join(full).strip() or "Generation stopped by user."
            save_reply(partial)
            raise

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
