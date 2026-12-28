"""End-to-end acceptance flow through real API endpoints and database persistence.

External AI provider calls are mocked (no live credentials); every other step uses
real serializers, permissions, views, Celery task functions and database writes.
"""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from apps.accounts.models import Permission, Role
from apps.ai_providers.models import AIModel, AIProvider
from apps.projects.services import run_project
from apps.subscriptions.models import Plan, Subscription

User = get_user_model()


class AcceptanceFlowTests(APITestCase):
    def auth(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_full_acceptance_flow(self):
        # --- Setup: providers, model, plans, super admin ---
        provider = AIProvider.objects.create(slug="openai", name="OpenAI", provider_type="openai")
        model = AIModel.objects.create(provider=provider, model_id="gpt-4o-mini", display_name="GPT-4o mini")
        free = Plan.objects.create(
            name="Free", slug="free", price="0.00", duration_days=365, project_credits=2,
            active_projects_limit=2, is_active=True,
        )
        free.available_providers.set([provider])
        pro = Plan.objects.create(
            name="Pro", slug="pro", price="29.00", duration_days=30, project_credits=30,
            active_projects_limit=3, is_active=True, priority=1,
        )
        pro.available_providers.set([provider])
        super_role = Role.objects.get(name="super_admin")
        admin = User.objects.create_user(email="root@test.com", username="rootadmin", password="StrongPass123!")
        admin.roles.add(super_role)

        # 1. Register user
        res = self.client.post(
            "/api/accounts/register/",
            {"email": "founder@test.com", "username": "founder", "password": "StrongPass123!", "password2": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        user = User.objects.get(email="founder@test.com")
        self.assertTrue(Subscription.objects.filter(user=user, plan=free, status="active").exists())

        # 2. Login
        res = self.client.post("/api/accounts/login/", {"email": "founder@test.com", "password": "StrongPass123!"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        user_token = res.data["access"]
        res = self.client.post("/api/accounts/login/", {"email": "root@test.com", "password": "StrongPass123!"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        admin_token = res.data["access"]

        # 3. Add API key (provider call mocked) and 4. validate key
        def fake_sync(key):
            key.status = "valid"
            key.available_models = ["gpt-4o-mini"]
            key.save()
            return key

        with patch("apps.ai_providers.services.sync_user_key", side_effect=fake_sync), \
                patch("apps.ai_providers.views.sync_user_key", side_effect=fake_sync):
            res = self.client.post(
                "/api/ai/keys/",
                {"provider": provider.id, "api_key": "sk-test-12345678", "label": "acceptance"},
                format="json",
                **self.auth(user_token),
            )
            self.assertEqual(res.status_code, 201, res.data)
            key_id = res.data["id"]
            res = self.client.post(f"/api/ai/keys/{key_id}/check/", **self.auth(user_token))
            self.assertEqual(res.status_code, 200, res.data)
            self.assertEqual(res.data["status"], "valid")
            self.assertNotIn("sk-test-12345678", str(res.data))

        # 5. Select model
        res = self.client.post(f"/api/ai/keys/{key_id}/set_model/", {"model_id": model.id}, format="json", **self.auth(user_token))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["selected_model"], model.id)

        # 6. Create project (Celery delay captured, then executed for real with mocked AI)
        with patch("apps.projects.views.project_tasks.run_project_task.delay") as delay:
            res = self.client.post(
                "/api/projects/",
                {"prompt": "Build a complete SaaS task manager with billing and admin roles", "title": "SaaS task manager", "provider_key_id": key_id, "model_id": model.id},
                format="json",
                **self.auth(user_token),
            )
            self.assertEqual(res.status_code, 201, res.data)
            project_id = res.data["id"]
            delay.assert_called_once_with(project_id)

        # 7-8. Generate plan and execute tasks (real engine, mocked AI responses)
        def fake_ai(project, system, user_prompt, max_tokens=4000, allow_fallback=True):
            if "senior software architect" in system:
                return json.dumps({
                    "summary": "SaaS task manager",
                    "architecture": "Django + React",
                    "tasks": [
                        {"step_id": "s2", "title": "Build UI", "description": "React UI", "dependencies": ["s1"], "complexity": "medium"},
                        {"step_id": "s1", "title": "Build API", "description": "Django API", "dependencies": [], "complexity": "medium"},
                    ],
                })
            if "final assembly" in system:
                return json.dumps({
                    "summary": "Done", "issues": [], "missing_requirements": [], "fix_tasks": [],
                    "final_output": "# Delivered SaaS task manager",
                })
            return "Task deliverable content"

        with patch("apps.projects.services._ai_call", side_effect=fake_ai):
            run_project(project_id)
        res = self.client.get(f"/api/projects/{project_id}/", **self.auth(user_token))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["status"], "completed")
        self.assertEqual(res.data["progress"], 100)
        tasks = res.data["tasks"]
        self.assertEqual([t["step_id"] for t in tasks], ["s1", "s2"])
        self.assertTrue(all(t["status"] == "completed" and t["output"] for t in tasks))

        # 9. Review final output
        res = self.client.get(f"/api/projects/{project_id}/assembly/", **self.auth(user_token))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertIn("Delivered SaaS task manager", res.data["final_output"])
        res = self.client.get(f"/api/projects/{project_id}/plan/", **self.auth(user_token))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["total_tasks"], 2)

        # 10. Create payment (client amount is ignored)
        res = self.client.post(
            "/api/payments/",
            {"plan": pro.id, "payment_method": "Bank transfer", "transaction_ref": "ACC-1", "amount": "0.01"},
            format="json",
            **self.auth(user_token),
        )
        self.assertEqual(res.status_code, 201, res.data)
        payment_id = res.data["id"]
        self.assertEqual(res.data["amount"], "29.00")

        # 11. Admin approves payment
        res = self.client.post(
            f"/api/payments/{payment_id}/approve/",
            {"duration_days": 30, "admin_note": "Acceptance check"},
            format="json",
            **self.auth(admin_token),
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["payment"]["status"], "approved")

        # 12. Subscription becomes active (latest active is Pro)
        res = self.client.get("/api/subscriptions/me/", **self.auth(user_token))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["plan"]["slug"], "pro")
        self.assertEqual(res.data["status"], "active")
        self.assertEqual(res.data["project_credits_remaining"], 30)

        # 13. Admin creates a user
        res = self.client.post(
            "/api/accounts/users/",
            {"email": "operator@test.com", "username": "operator", "password": "StrongPass123!", "roles": ["support"], "is_email_verified": True, "is_active": True},
            format="json",
            **self.auth(admin_token),
        )
        self.assertEqual(res.status_code, 201, res.data)
        operator_id = res.data["id"]

        # 14. Admin creates a custom role
        res = self.client.post(
            "/api/accounts/roles/",
            {"name": "Billing Reviewer", "description": "Reviews payments and views users", "permissions": []},
            format="json",
            **self.auth(admin_token),
        )
        self.assertEqual(res.status_code, 201, res.data)
        role_id = res.data["id"]
        self.assertEqual(res.data["name"], "billing_reviewer")

        # 15. Admin assigns permissions
        res = self.client.patch(
            f"/api/accounts/roles/{role_id}/",
            {"permissions": ["users.view", "payments.review"]},
            format="json",
            **self.auth(admin_token),
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(set(res.data["permission_codes"]), {"users.view", "payments.review"})
        res = self.client.post(
            f"/api/accounts/users/{operator_id}/change_role/",
            {"role": "billing_reviewer"},
            format="json",
            **self.auth(admin_token),
        )
        self.assertEqual(res.status_code, 200, res.data)
        role = Role.objects.get(id=role_id)
        self.assertTrue(Permission.objects.filter(codename="payments.review", roles=role).exists())
        # The custom role actually grants backend access and still enforces boundaries.
        res = self.client.post("/api/accounts/login/", {"email": "operator@test.com", "password": "StrongPass123!"}, format="json")
        operator_token = res.data["access"]
        self.assertEqual(self.client.get("/api/accounts/users/", **self.auth(operator_token)).status_code, 200)
        self.assertEqual(self.client.get("/api/payments/", **self.auth(operator_token)).status_code, 200)
        self.assertEqual(self.client.get("/api/system/", **self.auth(operator_token)).status_code, 403)

        # 16. Admin creates a plan with selected AI providers and models
        res = self.client.post(
            "/api/subscriptions/plans/",
            {
                "name": "Team", "slug": "team", "price": "49.00", "currency": "USD", "duration_days": 30,
                "project_credits": 50, "active_projects_limit": 5, "priority": 2, "display_order": 3,
                "features": ["50 credits"], "available_providers": [provider.id], "available_models": [model.id],
                "is_active": True,
            },
            format="json",
            **self.auth(admin_token),
        )
        self.assertEqual(res.status_code, 201, res.data)
        team = Plan.objects.get(slug="team")
        self.assertEqual(list(team.available_models.values_list("id", flat=True)), [model.id])

        # 17. Swagger documents and authenticates relevant endpoints
        res = self.client.get("/api/schema/")
        self.assertEqual(res.status_code, 200)
        schema_text = res.content.decode() if isinstance(res.content, bytes) else str(res.data)
        self.assertIn("jwtAuth", schema_text)
        self.assertIn("/api/accounts/roles/", schema_text)
        self.assertIn("/api/payments/{id}/receipt/", schema_text)
        self.assertEqual(self.client.get("/api/docs/").status_code, 200)
        self.assertEqual(self.client.get("/api/redoc/").status_code, 200)
        # Authenticated schema inventory via API Explorer
        res = self.client.get("/api/system/api-explorer/", **self.auth(admin_token))
        self.assertEqual(res.status_code, 200)
        self.assertGreater(res.data["count"], 100)
        self.assertTrue(res.data["websockets"])
