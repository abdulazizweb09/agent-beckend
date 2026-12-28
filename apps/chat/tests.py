from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from apps.accounts.models import Role
from apps.ai_providers.models import AIModel, AIProvider, UserAPIKey

from .models import Chat, ChatMessage

User = get_user_model()


class FakeClient:
    def chat(self, messages, model="", max_tokens=3000):
        return "Hello from fake AI"

    def stream_chat(self, messages, model="", max_tokens=3000):
        yield "Hello "
        yield "stream"


class ChatTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = AIProvider.objects.create(slug="chatopenai", name="OpenAI", provider_type="openai")
        cls.model = AIModel.objects.create(provider=cls.provider, model_id="gpt-4o-mini", display_name="GPT")
        cls.user = User.objects.create_user(email="chat@test.com", username="chat", password="StrongPass123!")
        cls.user.roles.add(Role.objects.get(name="user"))
        cls.other = User.objects.create_user(email="chatother@test.com", username="chatother", password="StrongPass123!")
        cls.key = UserAPIKey.objects.create(
            user=cls.user, provider=cls.provider, encrypted_key="x", status="valid", selected_model=cls.model
        )

    def test_chat_send_rename_archive_delete_preserves_project(self):
        from apps.projects.models import Project

        self.client.force_authenticate(self.user)
        chat = self.client.post("/api/chat/", {"title": "New Chat"}, format="json").data
        chat_id = chat["id"]
        with patch("apps.chat.views.get_client_for_key", return_value=FakeClient()):
            res = self.client.post(f"/api/chat/{chat_id}/send/", {"content": "Hello AI"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["content"], "Hello from fake AI")
        self.assertEqual(ChatMessage.objects.filter(chat_id=chat_id).count(), 2)
        res = self.client.post(f"/api/chat/{chat_id}/rename/", {"title": "Renamed"}, format="json")
        self.assertEqual(res.data["title"], "Renamed")
        res = self.client.post(f"/api/chat/{chat_id}/archive/", {"archived": True}, format="json")
        self.assertTrue(res.data["is_archived"])
        project = Project.objects.create(
            user=self.user, title="P", original_prompt="prompt", chat_id=chat_id, api_key=self.key, model=self.model, provider=self.provider
        )
        res = self.client.delete(f"/api/chat/{chat_id}/remove/")
        self.assertEqual(res.status_code, 204)
        project.refresh_from_db()
        self.assertIsNone(project.chat_id)

    def test_streaming_sends_sse_events(self):
        self.client.force_authenticate(self.user)
        chat_id = self.client.post("/api/chat/", {"title": "Stream"}, format="json").data["id"]
        with patch("apps.ai_providers.services.get_client_for_key", return_value=FakeClient()):
            res = self.client.post(f"/api/chat/{chat_id}/stream/", {"content": "Hi"}, format="json")
            self.assertEqual(res.status_code, 200)
            body = b"".join(res.streaming_content).decode()
        self.assertIn('"type": "delta"', body)
        self.assertIn('"type": "done"', body)
        self.assertEqual(ChatMessage.objects.filter(chat_id=chat_id, role="assistant").first().content, "Hello stream")

    def test_chat_isolation_and_messages_pagination(self):
        chat = Chat.objects.create(user=self.user, title="Mine")
        for i in range(5):
            ChatMessage.objects.create(chat=chat, role="user", content=f"m{i}")
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(f"/api/chat/{chat.id}/").status_code, 404)
        self.client.force_authenticate(self.user)
        res = self.client.get(f"/api/chat/{chat.id}/messages/?page=1&page_size=2")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["count"], 5)
        self.assertEqual(len(res.data["results"]), 2)
        self.assertTrue(res.data["has_next"])
        # search by message content
        res = self.client.get("/api/chat/?q=m3")
        self.assertEqual(res.data["count"], 1)

    def test_regenerate_replaces_last_assistant_message(self):
        self.client.force_authenticate(self.user)
        chat_id = self.client.post("/api/chat/", {"title": "Regen"}, format="json").data["id"]
        with patch("apps.chat.views.get_client_for_key", return_value=FakeClient()):
            self.client.post(f"/api/chat/{chat_id}/send/", {"content": "Hi"}, format="json")
            res = self.client.post(f"/api/chat/{chat_id}/regenerate/", {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(ChatMessage.objects.filter(chat_id=chat_id, role="assistant").count(), 1)
        self.assertEqual(ChatMessage.objects.filter(chat_id=chat_id, role="user").count(), 1)
