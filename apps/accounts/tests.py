from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from apps.ai_providers.models import AIModel, AIProvider, UserAPIKey
from apps.subscriptions.models import Plan

User = get_user_model()


def make_plan(**overrides):
    defaults = {
        "name": "Test Pro", "slug": "test-pro", "price": "29.00", "currency": "USD",
        "duration_days": 30, "project_credits": 5, "active_projects_limit": 3, "is_active": True,
    }
    defaults.update(overrides)
    return Plan.objects.create(**defaults)


class AuthAndRBACTests(APITestCase):
    def setUp(self):
        self.provider = AIProvider.objects.get_or_create(
            slug="openai", defaults={"name": "OpenAI", "provider_type": "openai"}
        )[0]
        self.plan = make_plan()
        self.admin = User.objects.create_user(email="admin@test.com", username="admin", password="StrongPass123!")
        self.admin.roles.add(self._role("admin"))
        self.superadmin = User.objects.create_user(email="super@test.com", username="super", password="StrongPass123!")
        self.superadmin.roles.add(self._role("super_admin"))
        self.user = User.objects.create_user(email="user@test.com", username="user", password="StrongPass123!")
        self.user.roles.add(self._role("user"))
        self.support = User.objects.create_user(email="support@test.com", username="support", password="StrongPass123!")
        self.support.roles.add(self._role("support"))
        self.moderator = User.objects.create_user(email="mod@test.com", username="mod", password="StrongPass123!")
        self.moderator.roles.add(self._role("moderator"))

    def _role(self, name):
        from apps.accounts.models import Role

        return Role.objects.get(name=name)

    def test_register_login_and_verify(self):
        res = self.client.post(
            "/api/accounts/register/",
            {"email": "new@test.com", "username": "new", "password": "StrongPass123!", "password2": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        token = res.data.get("verification_token")
        self.assertTrue(token)
        res2 = self.client.post("/api/accounts/verify-email/", {"token": token}, format="json")
        self.assertEqual(res2.status_code, 200)
        login = self.client.post(
            "/api/accounts/login/", {"email": "new@test.com", "password": "StrongPass123!"}, format="json"
        )
        self.assertEqual(login.status_code, 200)
        self.assertIn("access", login.data)
        self.assertIn("refresh", login.data)

    def test_registration_respects_plan_credit_on_free_plan(self):
        free = make_plan(slug="free", name="Free", price="0.00", project_credits=2, active_projects_limit=1)
        res = self.client.post(
            "/api/accounts/register/",
            {"email": "free@test.com", "username": "free", "password": "StrongPass123!", "password2": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        from apps.subscriptions.models import Subscription

        sub = Subscription.objects.get(user__email="free@test.com")
        self.assertEqual(sub.plan_id, free.id)
        self.assertEqual(sub.project_credits_remaining, 2)

    @override_settings(EXPOSE_AUTH_TOKENS=False)
    def test_password_reset_does_not_leak_token_when_disabled(self):
        res = self.client.post("/api/accounts/forgot-password/", {"email": "user@test.com"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("reset_token", res.data)

    def test_blocked_user_cannot_login(self):
        self.user.is_blocked = True
        self.user.save()
        res = self.client.post(
            "/api/accounts/login/", {"email": "user@test.com", "password": "StrongPass123!"}, format="json"
        )
        self.assertIn(res.status_code, (401, 403))

    def test_normal_user_cannot_access_admin_endpoints(self):
        self.client.force_authenticate(self.user)
        for url in ("/api/accounts/users/", "/api/audit/", "/api/system/", "/api/system/stats/"):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 403, f"{url} -> {res.status_code}")

    def test_support_can_view_users_but_cannot_block(self):
        self.client.force_authenticate(self.support)
        res = self.client.get("/api/accounts/users/")
        self.assertEqual(res.status_code, 200)
        res2 = self.client.post(f"/api/accounts/users/{self.user.id}/block/")
        self.assertEqual(res2.status_code, 403)

    def test_admin_can_block_and_unblock(self):
        self.client.force_authenticate(self.admin)
        res = self.client.post(f"/api/accounts/users/{self.user.id}/block/")
        self.assertEqual(res.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_blocked)
        res = self.client.post(f"/api/accounts/users/{self.user.id}/unblock/")
        self.assertEqual(res.status_code, 200)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_blocked)

    def test_only_super_admin_can_change_role(self):
        self.client.force_authenticate(self.admin)
        res = self.client.post(f"/api/accounts/users/{self.user.id}/change_role/", {"role": "admin"}, format="json")
        self.assertEqual(res.status_code, 403)
        self.client.force_authenticate(self.superadmin)
        res = self.client.post(f"/api/accounts/users/{self.user.id}/change_role/", {"role": "support"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.roles.filter(name="support").exists())

    def test_moderator_cannot_approve_payments(self):
        from apps.payments.models import PaymentRequest

        payment = PaymentRequest.objects.create(user=self.user, plan=self.plan, amount=self.plan.price)
        self.client.force_authenticate(self.moderator)
        res = self.client.post(f"/api/payments/{payment.id}/approve/")
        self.assertEqual(res.status_code, 403)

    def test_roles_permissions_endpoints(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/api/accounts/roles/").status_code, 200)
        self.assertEqual(self.client.get("/api/accounts/permissions/").status_code, 200)
        # admin cannot modify roles
        role = self._role("moderator")
        res = self.client.patch(f"/api/accounts/roles/{role.id}/", {"permissions": ["users.view"]}, format="json")
        self.assertEqual(res.status_code, 403)
        self.client.force_authenticate(self.superadmin)
        res = self.client.patch(f"/api/accounts/roles/{role.id}/", {"permissions": ["users.view"]}, format="json")
        self.assertEqual(res.status_code, 200, res.data)

    def test_ai_key_encrypted_and_model_selection(self):
        def fake_sync(key):
            key.status = "valid"
            key.available_models = ["gpt-4o-mini"]
            key.save()
            AIModel.objects.get_or_create(
                provider=key.provider, model_id="gpt-4o-mini", defaults={"display_name": "gpt-4o-mini"}
            )
            return key

        self.client.force_authenticate(self.user)
        with patch("apps.ai_providers.services.sync_user_key", side_effect=fake_sync):
            res = self.client.post(
                "/api/ai/keys/", {"provider": self.provider.id, "api_key": "sk-secret-value-123", "label": "mine"}, format="json"
            )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertNotIn("api_key", res.data)
        self.assertNotIn("sk-secret-value-123", str(res.data))
        key_obj = UserAPIKey.objects.get(id=res.data["id"])
        self.assertNotIn("sk-secret-value-123", key_obj.encrypted_key)
        self.assertEqual(key_obj.key_hint, "-123")
        model = AIModel.objects.get(provider=self.provider, model_id="gpt-4o-mini")
        # set model by DB id
        r1 = self.client.post(f"/api/ai/keys/{key_obj.id}/set_model/", {"model_id": model.id}, format="json")
        self.assertEqual(r1.status_code, 200, r1.data)
        # set model by provider model_id string
        r2 = self.client.post(f"/api/ai/keys/{key_obj.id}/set_model/", {"model_id": "gpt-4o-mini"}, format="json")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.assertEqual(r2.data["selected_model"], model.id)

    def test_user_cannot_access_another_users_key(self):
        other = User.objects.create_user(email="other@test.com", username="other", password="StrongPass123!")
        key = UserAPIKey.objects.create(user=other, provider=self.provider, encrypted_key="x")
        self.client.force_authenticate(self.user)
        res = self.client.get(f"/api/ai/keys/{key.id}/")
        self.assertEqual(res.status_code, 404)
