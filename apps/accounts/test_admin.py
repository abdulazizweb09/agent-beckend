"""Regression tests for admin panel operations, RBAC boundaries, plan enforcement and docs."""
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import Permission, Role
from apps.ai_providers.models import AIModel, AIProvider, UserAPIKey
from apps.audit.models import AuditLog
from apps.chat.models import Chat
from apps.payments.models import PaymentRequest
from apps.projects.models import Project, ProjectTask
from apps.subscriptions.models import Plan, Subscription
from apps.system.models import SystemSetting

User = get_user_model()


def make_plan(**overrides):
    defaults = {
        "name": "Pro", "slug": "pro-plan", "price": "29.00", "currency": "USD",
        "duration_days": 30, "project_credits": 5, "active_projects_limit": 3, "is_active": True,
    }
    defaults.update(overrides)
    return Plan.objects.create(**defaults)


class AdminTestBase(APITestCase):
    def setUp(self):
        self.role_super = Role.objects.get(name="super_admin")
        self.role_admin = Role.objects.get(name="admin")
        self.role_mod = Role.objects.get(name="moderator")
        self.role_support = Role.objects.get(name="support")
        self.role_user = Role.objects.get(name="user")

        self.superadmin = User.objects.create_user(email="super@test.com", username="super", password="StrongPass123!")
        self.superadmin.roles.add(self.role_super)
        self.admin = User.objects.create_user(email="admin@test.com", username="admin2", password="StrongPass123!")
        self.admin.roles.add(self.role_admin)
        self.moderator = User.objects.create_user(email="mod@test.com", username="mod", password="StrongPass123!")
        self.moderator.roles.add(self.role_mod)
        self.support = User.objects.create_user(email="support@test.com", username="support", password="StrongPass123!")
        self.support.roles.add(self.role_support)
        self.user = User.objects.create_user(email="user@test.com", username="plainuser", password="StrongPass123!")
        self.user.roles.add(self.role_user)
        self.other = User.objects.create_user(email="other@test.com", username="other", password="StrongPass123!")
        self.other.roles.add(self.role_user)

        self.provider = AIProvider.objects.create(slug="openai", name="OpenAI", provider_type="openai")
        self.provider_b = AIProvider.objects.create(slug="anthropic", name="Anthropic", provider_type="anthropic")
        self.model = AIModel.objects.create(provider=self.provider, model_id="gpt-4o-mini", display_name="GPT-4o mini")
        self.model_b = AIModel.objects.create(provider=self.provider_b, model_id="claude-3-5-sonnet", display_name="Claude")
        self.plan = make_plan()

    def as_user(self, user):
        self.client.force_authenticate(user)


class AdminUserManagementTests(AdminTestBase):
    def test_admin_can_create_user_with_hashed_password_and_roles(self):
        self.as_user(self.admin)
        res = self.client.post(
            "/api/accounts/users/",
            {
                "email": "Created@Example.com", "username": "createduser", "password": "StrongPass123!",
                "first_name": "Created", "last_name": "User", "roles": ["support"],
                "is_email_verified": True, "is_active": True,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        created = User.objects.get(email="created@example.com")
        self.assertTrue(created.check_password("StrongPass123!"))
        self.assertNotEqual(created.password, "StrongPass123!")
        self.assertTrue(created.roles.filter(name="support").exists())
        self.assertEqual(res.data["roles"], ["support"])
        self.assertTrue(AuditLog.objects.filter(action="user.create", target_id=str(created.id)).exists())

    def test_admin_create_user_validation(self):
        self.as_user(self.admin)
        res = self.client.post(
            "/api/accounts/users/",
            {"email": "user@test.com", "username": "newuser", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("email", res.data)
        res = self.client.post(
            "/api/accounts/users/",
            {"email": "new@test.com", "username": "plainuser", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("username", res.data)
        res = self.client.post(
            "/api/accounts/users/",
            {"email": "new@test.com", "username": "newuser", "password": "short"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("password", res.data)

    def test_normal_user_and_support_cannot_create_user(self):
        for user in (self.user, self.support, self.moderator):
            self.as_user(user)
            res = self.client.post(
                "/api/accounts/users/",
                {"email": "x@test.com", "username": "xuser", "password": "StrongPass123!"},
                format="json",
            )
            self.assertEqual(res.status_code, 403)

    def test_admin_cannot_assign_super_admin_role(self):
        self.as_user(self.admin)
        res = self.client.post(
            "/api/accounts/users/",
            {"email": "esc@test.com", "username": "esc", "password": "StrongPass123!", "roles": ["super_admin"]},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertFalse(User.objects.filter(email="esc@test.com").exists())

    def test_super_admin_can_assign_super_admin_role(self):
        self.as_user(self.superadmin)
        res = self.client.post(
            "/api/accounts/users/",
            {"email": "super2@test.com", "username": "super2", "password": "StrongPass123!", "roles": ["super_admin"]},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(User.objects.get(email="super2@test.com").roles.filter(name="super_admin").exists())

    def test_admin_can_edit_user_and_reset_password(self):
        self.as_user(self.admin)
        res = self.client.patch(
            f"/api/accounts/users/{self.user.id}/",
            {"first_name": "Edited", "roles": ["support"], "password": "NewStrongPass123!"},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Edited")
        self.assertTrue(self.user.check_password("NewStrongPass123!"))
        self.assertTrue(self.user.roles.filter(name="support").exists())
        self.assertTrue(AuditLog.objects.filter(action="user.update", target_id=str(self.user.id)).exists())

    def test_admin_cannot_edit_super_admin_or_change_own_roles(self):
        self.as_user(self.admin)
        res = self.client.patch(f"/api/accounts/users/{self.superadmin.id}/", {"first_name": "Hacked"}, format="json")
        self.assertEqual(res.status_code, 403)
        res = self.client.patch(f"/api/accounts/users/{self.admin.id}/", {"roles": ["super_admin"]}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(self.admin.roles.filter(name="super_admin").exists())

    def test_delete_protections(self):
        self.as_user(self.admin)
        res = self.client.delete(f"/api/accounts/users/{self.superadmin.id}/")
        self.assertEqual(res.status_code, 403)
        res = self.client.delete(f"/api/accounts/users/{self.admin.id}/")
        self.assertEqual(res.status_code, 403)
        res = self.client.delete(f"/api/accounts/users/{self.user.id}/")
        self.assertEqual(res.status_code, 204)
        self.assertFalse(User.objects.filter(id=self.user.id).exists())
        self.assertTrue(AuditLog.objects.filter(action="user.delete").exists())

    def test_user_overview_returns_metadata_without_secrets(self):
        UserAPIKey.objects.create(
            user=self.user, provider=self.provider, encrypted_key="ENCRYPTED_SECRET", key_hint="1234",
            status="valid", selected_model=self.model, label="mine",
        )
        self.as_user(self.admin)
        res = self.client.get(f"/api/accounts/users/{self.user.id}/overview/")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertIn("subscriptions", res.data)
        self.assertIn("projects", res.data)
        self.assertIn("payments", res.data)
        self.assertEqual(res.data["api_keys"][0]["key_hint"], "1234")
        self.assertNotIn("ENCRYPTED_SECRET", str(res.data))
        self.assertNotIn("encrypted_key", str(res.data))

    def test_support_can_view_but_not_edit_users(self):
        self.as_user(self.support)
        self.assertEqual(self.client.get("/api/accounts/users/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/accounts/users/{self.user.id}/overview/").status_code, 200)
        res = self.client.patch(f"/api/accounts/users/{self.user.id}/", {"first_name": "Nope"}, format="json")
        self.assertEqual(res.status_code, 403)


class RoleAndPermissionTests(AdminTestBase):
    def test_custom_role_create_update_assign_and_delete(self):
        self.as_user(self.superadmin)
        res = self.client.post(
            "/api/accounts/roles/",
            {"name": "Content Manager", "description": "Plans and providers", "permissions": ["plans.manage", "providers.manage"]},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        role = Role.objects.get(name="content_manager")
        self.assertFalse(role.is_system)
        self.assertEqual(set(role.permissions.values_list("codename", flat=True)), {"plans.manage", "providers.manage"})

        res = self.client.post(f"/api/accounts/users/{self.user.id}/change_role/", {"role": "content_manager"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertTrue(self.user.roles.filter(name="content_manager").exists())
        self.user.refresh_from_db()
        self.assertTrue(self.user.has_perm_code("plans.manage"))
        self.assertFalse(self.user.has_perm_code("payments.review"))

        res = self.client.patch(f"/api/accounts/roles/{role.id}/", {"description": "Updated", "permissions": ["plans.manage"]}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(list(role.permissions.values_list("codename", flat=True)), ["plans.manage"])
        res = self.client.delete(f"/api/accounts/roles/{role.id}/")
        self.assertEqual(res.status_code, 204)
        self.assertTrue(AuditLog.objects.filter(action="role.delete").exists())

    def test_role_validation_and_system_protection(self):
        self.as_user(self.superadmin)
        res = self.client.post("/api/accounts/roles/", {"name": "admin"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/accounts/roles/", {"name": "x"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/accounts/roles/", {"name": "Bad Name!"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.delete(f"/api/accounts/roles/{self.role_support.id}/")
        self.assertEqual(res.status_code, 400)
        res = self.client.patch(f"/api/accounts/roles/{self.role_super.id}/", {"permissions": ["users.view"]}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.patch(f"/api/accounts/roles/{self.role_support.id}/", {"name": "renamed"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_non_super_admin_role_manager_cannot_escalate(self):
        # Admin role does not include roles.manage by default -> 403.
        self.as_user(self.admin)
        res = self.client.post("/api/accounts/roles/", {"name": "custom_role"}, format="json")
        self.assertEqual(res.status_code, 403)
        # A custom role manager holds roles.manage + users.view only.
        role_mgr_role = Role.objects.create(name="role_manager", description="Manages custom roles")
        role_mgr_role.permissions.set(Permission.objects.filter(codename__in=["roles.manage", "users.view", "roles.view"]))
        role_mgr = User.objects.create_user(email="rolemgr@test.com", username="rolemgr", password="StrongPass123!")
        role_mgr.roles.add(role_mgr_role)
        self.as_user(role_mgr)
        res = self.client.post("/api/accounts/roles/", {"name": "mod_only", "permissions": ["payments.review"]}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/accounts/roles/", {"name": "mod_only", "permissions": ["users.view"]}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        # Cannot edit a system role either.
        res = self.client.patch(f"/api/accounts/roles/{self.role_support.id}/", {"permissions": ["users.view"]}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_cannot_change_own_role_or_demote_last_super_admin(self):
        self.as_user(self.superadmin)
        res = self.client.post(f"/api/accounts/users/{self.superadmin.id}/change_role/", {"role": "user"}, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertTrue(self.superadmin.roles.filter(name="super_admin").exists())

    def test_roles_list_includes_users(self):
        self.as_user(self.admin)
        res = self.client.get("/api/accounts/roles/")
        self.assertEqual(res.status_code, 200)
        roles = res.data["results"]
        support = next(r for r in roles if r["name"] == "support")
        self.assertIn("users", support)
        self.assertTrue(any(u["email"] == "support@test.com" for u in support["users"]))


class AIProviderAndModelTests(AdminTestBase):
    def test_provider_crud_validation(self):
        self.as_user(self.admin)
        res = self.client.post(
            "/api/ai/providers/",
            {"slug": "custom-one", "name": "Custom One", "provider_type": "custom", "api_base_url": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            "/api/ai/providers/",
            {"slug": "custom-one", "name": "Custom One", "provider_type": "custom", "api_base_url": "ftp://bad"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            "/api/ai/providers/",
            {"slug": "custom-one", "name": "Custom One", "provider_type": "custom", "api_base_url": "https://api.custom.test/v1"},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        res = self.client.post(
            "/api/ai/providers/",
            {"slug": "custom-one", "name": "Dup", "provider_type": "openai"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        pid = AIProvider.objects.get(slug="custom-one").id
        res = self.client.patch(f"/api/ai/providers/{pid}/", {"name": "Custom Renamed"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        res = self.client.delete(f"/api/ai/providers/{pid}/")
        self.assertEqual(res.status_code, 204)
        self.assertTrue(AuditLog.objects.filter(action="provider.delete").exists())

    def test_model_crud_and_duplicate_prevention(self):
        self.as_user(self.admin)
        res = self.client.post(
            "/api/ai/models/",
            {"provider": self.provider.id, "model_id": "gpt-4o", "display_name": "GPT-4o", "max_context_tokens": 128000},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        res = self.client.post(
            "/api/ai/models/",
            {"provider": self.provider.id, "model_id": "GPT-4O", "display_name": "Dup"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            "/api/ai/models/",
            {"provider": self.provider.id, "model_id": "badctx", "display_name": "Bad", "max_context_tokens": 10},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        mid = AIModel.objects.get(model_id="gpt-4o").id
        res = self.client.patch(f"/api/ai/models/{mid}/", {"is_active": False}, format="json")
        self.assertEqual(res.status_code, 200)
        res = self.client.delete(f"/api/ai/models/{mid}/")
        self.assertEqual(res.status_code, 204)

    def test_provider_list_shows_counts(self):
        self.as_user(self.admin)
        res = self.client.get("/api/ai/providers/")
        self.assertEqual(res.status_code, 200)
        row = next(r for r in res.data["results"] if r["slug"] == "openai")
        self.assertEqual(row["models_count"], 1)

    def test_model_display_name_is_optional(self):
        self.as_user(self.admin)
        res = self.client.post(
            "/api/ai/models/",
            {"provider": self.provider.id, "model_id": "qa-model", "display_name": ""},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["display_name"], "qa-model")


class PlanAndEnforcementTests(AdminTestBase):
    def test_plan_validation(self):
        self.as_user(self.superadmin)
        res = self.client.post("/api/subscriptions/plans/", {"name": "Bad", "slug": "bad", "price": "-1"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/subscriptions/plans/", {"name": "Bad", "slug": "bad", "duration_days": 0}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            "/api/subscriptions/plans/",
            {"name": "Mismatch", "slug": "mismatch", "available_providers": [self.provider.id], "available_models": [self.model_b.id]},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            "/api/subscriptions/plans/",
            {
                "name": "Restricted", "slug": "restricted", "price": "12.50", "currency": "USD",
                "duration_days": 30, "project_credits": 2, "active_projects_limit": 1, "priority": 1,
                "display_order": 5, "features": ["x"], "available_providers": [self.provider.id],
                "available_models": [self.model.id], "is_active": True,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        plan = Plan.objects.get(slug="restricted")
        self.assertEqual(list(plan.available_models.values_list("id", flat=True)), [self.model.id])

    def _subscription(self, plan, user=None):
        user = user or self.user
        return Subscription.objects.create(
            user=user, plan=plan, status="active", started_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=30), project_credits_remaining=5,
        )

    def _key(self, user, provider, model, valid=True):
        return UserAPIKey.objects.create(
            user=user, provider=provider, encrypted_key="x", key_hint="1234",
            status="valid" if valid else "invalid", selected_model=model,
        )

    def test_project_creation_enforces_plan_provider_and_model(self):
        restricted = make_plan(slug="restricted", name="Restricted")
        restricted.available_providers.set([self.provider])
        restricted.available_models.set([self.model])
        self._subscription(restricted)
        key_b = self._key(self.user, self.provider_b, self.model_b)
        self.as_user(self.user)
        with patch("apps.projects.views.project_tasks.run_project_task.delay") as delay:
            res = self.client.post(
                "/api/projects/",
                {"prompt": "Build a complete analytics dashboard", "provider_key_id": key_b.id, "model_id": self.model_b.id},
                format="json",
            )
            self.assertEqual(res.status_code, 400, res.data)
            self.assertIn("plan", res.data["detail"].lower())
            delay.assert_not_called()
        key_a = self._key(self.user, self.provider, self.model)
        with patch("apps.projects.views.project_tasks.run_project_task.delay") as delay:
            res = self.client.post(
                "/api/projects/",
                {"prompt": "Build a complete analytics dashboard", "provider_key_id": key_a.id, "model_id": self.model.id},
                format="json",
            )
            self.assertEqual(res.status_code, 201, res.data)
            delay.assert_called_once()
        self.assertTrue(Project.objects.filter(user=self.user).exists())

    def test_set_model_enforces_plan(self):
        restricted = make_plan(slug="restricted-2", name="Restricted 2")
        restricted.available_providers.set([self.provider])
        restricted.available_models.set([self.model])
        self._subscription(restricted)
        key_b = self._key(self.user, self.provider_b, None)
        self.as_user(self.user)
        res = self.client.post(f"/api/ai/keys/{key_b.id}/set_model/", {"model_id": self.model_b.id}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("plan", res.data["detail"].lower())
        key_a = self._key(self.user, self.provider, None)
        res = self.client.post(f"/api/ai/keys/{key_a.id}/set_model/", {"model_id": self.model.id}, format="json")
        self.assertEqual(res.status_code, 200, res.data)

    def test_inactive_plan_hidden_from_public_list(self):
        make_plan(slug="hidden-plan", name="Hidden", is_active=False)
        res = self.client.get("/api/subscriptions/plans/")
        self.assertEqual(res.status_code, 200)
        slugs = [p["slug"] for p in res.data["results"] if isinstance(res.data, dict)] if isinstance(res.data, dict) else [p["slug"] for p in res.data]
        self.assertNotIn("hidden-plan", slugs)
        self.as_user(self.superadmin)
        res = self.client.get("/api/subscriptions/plans/")
        slugs = [p["slug"] for p in res.data["results"]] if isinstance(res.data, dict) else [p["slug"] for p in res.data]
        self.assertIn("hidden-plan", slugs)


class SubscriptionAdminTests(AdminTestBase):
    def test_grant_change_extend_revoke_persist_and_audit(self):
        sub2 = make_plan(slug="max-plan", name="Max", project_credits=100, duration_days=60)
        self.as_user(self.admin)
        res = self.client.post(
            f"/api/subscriptions/{self.user.id}/grant/",
            {"user_id": self.user.id, "plan_id": self.plan.id, "duration_days": 10},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        sub = Subscription.objects.get(id=res.data["id"])
        self.assertEqual(sub.status, "active")
        self.assertEqual(sub.project_credits_remaining, 5)

        res = self.client.post(f"/api/subscriptions/{sub.id}/change_plan/", {"plan_id": sub2.id}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        sub.refresh_from_db()
        self.assertEqual(sub.plan_id, sub2.id)
        self.assertEqual(sub.project_credits_remaining, 100)
        self.assertEqual(sub.plan_snapshot["slug"], "max-plan")

        old_expiry = min(sub.expires_at, timezone.now())
        res = self.client.post(f"/api/subscriptions/{sub.id}/extend/", {"days": 15}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        sub.refresh_from_db()
        self.assertGreater(sub.expires_at, old_expiry + timedelta(days=14))

        res = self.client.post(f"/api/subscriptions/{sub.id}/revoke/")
        self.assertEqual(res.status_code, 200, res.data)
        sub.refresh_from_db()
        self.assertEqual(sub.status, "cancelled")
        for action in ("subscription.grant", "subscription.change_plan", "subscription.extend", "subscription.revoke"):
            self.assertTrue(AuditLog.objects.filter(action=action).exists(), action)

    def test_subscription_actions_require_permission(self):
        sub = Subscription.objects.create(
            user=self.user, plan=self.plan, status="active", started_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=30), project_credits_remaining=5,
        )
        self.as_user(self.user)
        res = self.client.post(f"/api/subscriptions/{sub.id}/extend/", {"days": 5}, format="json")
        self.assertEqual(res.status_code, 403)
        res = self.client.post(f"/api/subscriptions/{sub.id}/change_plan/", {"plan_id": self.plan.id}, format="json")
        self.assertEqual(res.status_code, 403)
        self.as_user(self.support)
        res = self.client.post(f"/api/subscriptions/{sub.id}/revoke/")
        self.assertEqual(res.status_code, 403)


class PaymentAdminTests(AdminTestBase):
    def setUp(self):
        super().setUp()
        self.media_dir = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media_dir)
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        super().tearDown()

    def _create_payment(self, with_receipt=False):
        self.as_user(self.user)
        receipt = SimpleUploadedFile("receipt.png", b"\x89PNG\r\n\x1a\nfake", content_type="image/png") if with_receipt else None
        payload = {"plan": self.plan.id, "payment_method": "Bank", "transaction_ref": "TX-1", "amount": "0.01"}
        if receipt:
            payload["receipt"] = receipt
        res = self.client.post("/api/payments/", payload, format="multipart")
        self.assertEqual(res.status_code, 201, res.data)
        return PaymentRequest.objects.get(id=res.data["id"]), res.data

    def test_amount_is_taken_from_plan_not_client(self):
        payment, data = self._create_payment(with_receipt=True)
        self.assertEqual(str(payment.amount), "29.00")
        self.assertEqual(payment.status, "pending")
        # Serializer exposes the protected endpoint, never a public media URL.
        self.assertEqual(data["receipt_url"], f"/api/payments/{payment.id}/receipt/")
        self.assertNotIn("receipt", data)

    def test_approve_once_creates_single_subscription(self):
        payment, _ = self._create_payment()
        self.as_user(self.support)  # support has payments.review
        res = self.client.post(f"/api/payments/{payment.id}/approve/", {"duration_days": 30, "admin_note": "ok"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Subscription.objects.filter(user=self.user, plan=self.plan).count(), 1)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "approved")
        self.assertEqual(payment.admin_note, "ok")
        res = self.client.post(f"/api/payments/{payment.id}/approve/", {}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Subscription.objects.filter(user=self.user, plan=self.plan).count(), 1)
        self.assertTrue(AuditLog.objects.filter(action="payment.approve").exists())

    def test_reject_with_reason_and_notification(self):
        payment, _ = self._create_payment()
        self.as_user(self.admin)
        res = self.client.post(f"/api/payments/{payment.id}/reject/", {"reason": "Bad receipt", "admin_note": "Checked"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "rejected")
        self.assertEqual(payment.rejection_reason, "Bad receipt")
        self.assertFalse(Subscription.objects.filter(user=self.user, plan=self.plan).exists())
        self.assertTrue(self.user.notifications.filter(title="Payment rejected").exists())

    def test_moderator_cannot_approve_or_reject(self):
        payment, _ = self._create_payment()
        self.as_user(self.moderator)
        self.assertEqual(self.client.post(f"/api/payments/{payment.id}/approve/").status_code, 403)
        self.assertEqual(self.client.post(f"/api/payments/{payment.id}/reject/", {"reason": "x"}, format="json").status_code, 403)
        # Moderators without payments.review cannot see other users' payments.
        self.assertEqual(self.client.get(f"/api/payments/{payment.id}/").status_code, 404)

    def test_receipt_access_is_private(self):
        payment, _ = self._create_payment(with_receipt=True)
        self.as_user(self.user)
        res = self.client.get(f"/api/payments/{payment.id}/receipt/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(b"".join(res.streaming_content), b"\x89PNG\r\n\x1a\nfake")
        self.as_user(self.other)
        res = self.client.get(f"/api/payments/{payment.id}/receipt/")
        self.assertIn(res.status_code, (403, 404))
        self.as_user(self.admin)
        res = self.client.get(f"/api/payments/{payment.id}/receipt/")
        self.assertEqual(res.status_code, 200)
        # Direct media URL is blocked.
        res = self.client.get(f"/media/{payment.receipt.name}")
        self.assertEqual(res.status_code, 404)

    def test_reviewer_can_update_admin_note_and_reference_only(self):
        payment, _ = self._create_payment()
        self.as_user(self.admin)
        res = self.client.patch(f"/api/payments/{payment.id}/", {"admin_note": "Checked bank", "transaction_ref": "TX-NEW"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        payment.refresh_from_db()
        self.assertEqual(payment.admin_note, "Checked bank")
        self.assertEqual(payment.transaction_ref, "TX-NEW")
        res = self.client.patch(f"/api/payments/{payment.id}/", {"amount": "1.00", "status": "approved"}, format="json")
        self.assertEqual(res.status_code, 400)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "pending")
        self.assertEqual(str(payment.amount), "29.00")


class SystemSettingTests(AdminTestBase):
    def test_setting_crud_validation_and_audit(self):
        self.as_user(self.admin)
        res = self.client.post("/api/system/", {"key": "custom_setting", "value": "abc", "description": "Test"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        sid = res.data["id"]
        self.assertEqual(res.data["updated_by_email"], "admin@test.com")
        res = self.client.post("/api/system/", {"key": "custom_setting", "value": "dup"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/system/", {"key": "Bad Key!", "value": "x"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.patch(f"/api/system/{sid}/", {"value": "updated"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(SystemSetting.objects.get(id=sid).value, "updated")
        res = self.client.delete(f"/api/system/{sid}/")
        self.assertEqual(res.status_code, 204)
        self.assertTrue(AuditLog.objects.filter(action="setting.delete", target_id="custom_setting").exists())

    def test_sensitive_values_are_masked_and_kept_when_placeholder_submitted(self):
        setting = SystemSetting.objects.create(key="smtp_password", value="super-secret-value")
        self.as_user(self.admin)
        res = self.client.get("/api/system/")
        self.assertEqual(res.status_code, 200)
        rows = res.data["results"] if isinstance(res.data, dict) else res.data
        row = next(r for r in rows if r["key"] == "smtp_password")
        self.assertEqual(row["value"], "••••••")
        self.assertTrue(row["is_sensitive"])
        self.assertNotIn("super-secret-value", str(res.data))
        # Saving the masked placeholder keeps the old secret.
        res = self.client.patch(f"/api/system/{setting.id}/", {"value": "••••••"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        setting.refresh_from_db()
        self.assertEqual(setting.value, "super-secret-value")
        # A new secret replaces it and is not returned.
        res = self.client.patch(f"/api/system/{setting.id}/", {"value": "new-secret-value"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("new-secret-value", str(res.data))
        setting.refresh_from_db()
        self.assertEqual(setting.value, "new-secret-value")

    def test_public_settings_never_expose_sensitive_keys(self):
        SystemSetting.objects.create(key="api_secret", value="hidden")
        res = self.client.get("/api/system/public/")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("api_secret", res.data)


class RBACBoundaryTests(AdminTestBase):
    def test_stats_accepts_any_admin_permission(self):
        # support has users.view + payments.review (list of codes on stats endpoint)
        self.as_user(self.support)
        self.assertEqual(self.client.get("/api/system/stats/").status_code, 200)
        self.as_user(self.user)
        self.assertEqual(self.client.get("/api/system/stats/").status_code, 403)

    def test_project_management_permission_boundary(self):
        project = Project.objects.create(user=self.user, title="P", original_prompt="prompt long enough", provider=self.provider)
        # moderator has projects.view_all + projects.manage
        self.as_user(self.moderator)
        self.assertEqual(self.client.get(f"/api/projects/{project.id}/").status_code, 200)
        res = self.client.post(f"/api/projects/{project.id}/pause/")
        self.assertEqual(res.status_code, 200, res.data)
        # Remove projects.manage -> view still allowed, modify forbidden.
        self.role_mod.permissions.remove(Permission.objects.get(codename="projects.manage"))
        res = self.client.post(f"/api/projects/{project.id}/cancel/")
        self.assertEqual(res.status_code, 403)
        self.as_user(self.other)
        self.assertEqual(self.client.get(f"/api/projects/{project.id}/").status_code, 404)

    def test_chat_moderation_requires_chats_manage(self):
        chat = Chat.objects.create(user=self.user, title="User chat")
        self.as_user(self.moderator)
        # chats.view_all lets moderators read, but not delete/archive.
        self.assertEqual(self.client.get(f"/api/chat/{chat.id}/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/chat/{chat.id}/messages/").status_code, 200)
        res = self.client.post(f"/api/chat/{chat.id}/archive/", {"archived": True}, format="json")
        self.assertIn(res.status_code, (403, 404))
        res = self.client.delete(f"/api/chat/{chat.id}/remove/")
        self.assertIn(res.status_code, (403, 404))
        # Admin role has chats.manage via migration.
        self.as_user(self.admin)
        res = self.client.post(f"/api/chat/{chat.id}/archive/", {"archived": True}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        res = self.client.delete(f"/api/chat/{chat.id}/remove/")
        self.assertEqual(res.status_code, 204)
        self.assertFalse(Chat.objects.filter(id=chat.id).exists())

    def test_notification_broadcast_permission_and_audit(self):
        self.as_user(self.user)
        res = self.client.post("/api/notifications/broadcast/", {"title": "Hi"}, format="json")
        self.assertEqual(res.status_code, 403)
        self.as_user(self.admin)
        res = self.client.post("/api/notifications/broadcast/", {"title": "Maintenance", "message": "Tonight"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertGreaterEqual(res.data["count"], 2)
        self.assertTrue(self.user.notifications.filter(title="Maintenance").exists())
        self.assertTrue(AuditLog.objects.filter(action="notification.broadcast").exists())
        res = self.client.get("/api/notifications/sent/", {"search": "Maintenance"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(any(n["title"] == "Maintenance" for n in res.data["results"]))

    def test_audit_is_read_only(self):
        self.as_user(self.superadmin)
        log = AuditLog.objects.create(action="test.action", target_type="x", target_id="1")
        res = self.client.get(f"/api/audit/{log.id}/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.client.patch(f"/api/audit/{log.id}/", {"action": "changed"}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(f"/api/audit/{log.id}/").status_code, 405)

    def test_task_monitor_fields_and_permission(self):
        project = Project.objects.create(user=self.user, title="P", original_prompt="prompt long enough", provider=self.provider)
        task = ProjectTask.objects.create(
            project=project, step_id="s1", order=0, title="Step 1", dependencies=["s0"],
            status="completed", started_at=timezone.now() - timedelta(seconds=5), completed_at=timezone.now(),
        )
        self.as_user(self.user)
        self.assertEqual(self.client.get("/api/projects/admin/tasks/").status_code, 403)
        self.as_user(self.admin)
        res = self.client.get("/api/projects/admin/tasks/")
        self.assertEqual(res.status_code, 200)
        row = next(r for r in res.data["results"] if r["id"] == task.id)
        self.assertIn("duration_seconds", row)
        self.assertEqual(row["dependencies"], ["s0"])
        self.assertIsNotNone(row["duration_seconds"])


class SchemaAndDocsTests(AdminTestBase):
    def test_schema_swagger_redoc_load(self):
        res = self.client.get("/api/schema/")
        self.assertEqual(res.status_code, 200)
        res = self.client.get("/api/docs/")
        self.assertEqual(res.status_code, 200)
        res = self.client.get("/api/redoc/")
        self.assertEqual(res.status_code, 200)

    def test_docs_index_aliases_and_local_assets(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        body = res.content.decode()
        self.assertIn("/api/docs/", body)
        self.assertIn("/api/redoc/", body)
        self.assertIn("/admin/", body)
        for alias, target in (
            ("/swagger/", "/api/docs/"), ("/docs/", "/api/docs/"),
            ("/redoc/", "/api/redoc/"), ("/api/", "/api/docs/"),
        ):
            res = self.client.get(alias)
            self.assertEqual(res.status_code, 302, alias)
            self.assertEqual(res["Location"], target, alias)
        docs = self.client.get("/api/docs/").content.decode()
        self.assertIn("/static/vendor/swagger-ui/swagger-ui-bundle.js", docs)
        self.assertNotIn("cdn.jsdelivr.net", docs)
        redoc = self.client.get("/api/redoc/").content.decode()
        self.assertIn("/static/vendor/redoc/bundles/redoc.standalone.js", redoc)
        self.assertNotIn("cdn.jsdelivr.net", redoc)

    def test_schema_has_security_errors_and_summaries(self):
        from apps.system.explorer import build_endpoint_inventory

        self.as_user(self.superadmin)
        inv = build_endpoint_inventory()
        self.assertGreater(inv["count"], 100)
        self.assertTrue(inv["websockets"])
        for ep in inv["endpoints"]:
            self.assertTrue(ep["summary"], f"missing summary: {ep['method']} {ep['path']}")
            self.assertTrue(ep["description"], f"missing description: {ep['method']} {ep['path']}")
        schema = self.client.get("/api/schema/").data
        # Schema may be returned as bytes/YAML depending on Accept header.
        text = schema if isinstance(schema, str) else str(schema)
        self.assertIn("jwtAuth", text)
        self.assertIn("/api/accounts/login/", text)
        self.assertIn("/api/payments/{id}/receipt/", text)

    def test_api_explorer_test_requires_permission(self):
        self.as_user(self.user)
        res = self.client.post("/api/system/api-explorer/test/", {"method": "GET", "path": "/api/subscriptions/plans/"}, format="json")
        self.assertEqual(res.status_code, 403)
        self.as_user(self.superadmin)
        res = self.client.post("/api/system/api-explorer/test/", {"method": "GET", "path": "/api/subscriptions/plans/"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["status_code"], 200)
