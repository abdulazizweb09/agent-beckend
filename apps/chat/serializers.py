from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import Chat, ChatMessage


class ChatMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatMessage
        fields = "__all__"
        read_only_fields = ("chat", "created_at")


class ChatSerializer(serializers.ModelSerializer):
    message_count = serializers.SerializerMethodField()
    last_message = serializers.SerializerMethodField()
    user_email = serializers.CharField(source="user.email", read_only=True)

    class Meta:
        model = Chat
        fields = (
            "id", "title", "summary", "is_archived", "created_at", "updated_at",
            "message_count", "last_message", "user_email",
        )
        read_only_fields = ("user", "created_at", "updated_at")

    @extend_schema_field(OpenApiTypes.INT)
    def get_message_count(self, obj) -> int:
        return obj.messages.count()

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_last_message(self, obj) -> dict | None:
        last = obj.messages.order_by("-created_at").only("content", "role", "created_at").first()
        if not last:
            return None
        return {"role": last.role, "content": last.content[:160], "created_at": last.created_at}


class ChatDetailSerializer(ChatSerializer):
    messages = ChatMessageSerializer(many=True, read_only=True)

    class Meta(ChatSerializer.Meta):
        fields = ChatSerializer.Meta.fields + ("messages",)
