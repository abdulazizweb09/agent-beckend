import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.ai_providers.models import AIModel, AIProvider, UserAPIKey
from apps.accounts.models import Role
from apps.subscriptions.models import Plan, Subscription

from .models import FinalAssembly, Project, ProjectTask
from .services import PlanGenerationError, _validate_plan, cancel_project, pause_project, run_project

User = get_user_model()


def plan_json(tasks):
    return json.dumps({"summary": "A test project", "architecture": "Simple architecture", "tasks": tasks})


class EngineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = AIProvider.objects.create(slug="openai", name="OpenAI", provider_type="openai")
        cls.model = AIModel.objects.create(provider=cls.provider, model_id="gpt-4o-mini", display_name="GPT")
        cls.user = User.objects.create_user(email="engine@test.com", username="engine", password="StrongPass123!")
        cls.key = UserAPIKey.objects.create(
            user=cls.user, provider=cls.provider, encrypted_key="x", status="valid",
            selected_model=cls.model, available_models=["gpt-4o-mini"],
        )

    def make_project(self, prompt="Build a todo app"):
        return Project.objects.create(
            user=self.user, title="Test", original_prompt=prompt,
            api_key=self.key, model=self.model, provider=self.provider,
        )

    def fake_ai(self, calls, fail_task=False):
        def _fake(project, system, user_prompt, max_tokens=4000, allow_fallback=True):
            if "senior software architect" in system:
                calls.append("plan")
                return plan_json([
                    {"step_id": "s2", "title": "Second", "description": "Do second", "requirements": "", "expected_result": "", "dependencies": ["s1"], "complexity": "low"},
                    {"step_id": "s1", "title": "First", "description": "Do first", "requirements": "", "expected_result": "", "dependencies": [], "complexity": "low"},
                ])
            if "final assembly" in system:
                calls.append("assembly")
                return json.dumps({
                    "summary": "Done", "issues": [], "missing_requirements": [], "fix_tasks": [],
                    "final_output": "# Final deliverable",
                })
            calls.append("task")
            if fail_task:
                raise RuntimeError("provider exploded")
            return "Task output content"
        return _fake

    def test_plan_validation_orders_and_rejects_cycles(self):
        data = {
            "summary": "x", "architecture": "y", "tasks": [
                {"step_id": "b", "title": "B", "dependencies": ["a"]},
                {"step_id": "a", "title": "A", "dependencies": []},
            ],
        }
        out = _validate_plan(data)
        self.assertEqual([t["step_id"] for t in out["tasks"]], ["a", "b"])
        with self.assertRaises(PlanGenerationError):
            _validate_plan({"tasks": [{"step_id": "a", "title": "A", "dependencies": ["b"]}, {"step_id": "b", "title": "B", "dependencies": ["a"]}]})
        with self.assertRaises(PlanGenerationError):
            _validate_plan({"tasks": [{"step_id": "a", "title": "A", "dependencies": ["missing"]}]})
        with self.assertRaises(PlanGenerationError):
            _validate_plan({"tasks": []})

    def test_run_project_full_flow_with_dependencies(self):
        project = self.make_project()
        calls = []
        with patch("apps.projects.services._ai_call", side_effect=self.fake_ai(calls)):
            run_project(project.id)
        project.refresh_from_db()
        self.assertEqual(project.status, "completed")
        self.assertEqual(project.progress, 100)
        tasks = list(project.tasks.order_by("order"))
        self.assertEqual([t.step_id for t in tasks], ["s1", "s2"])
        self.assertTrue(all(t.status == "completed" for t in tasks))
        self.assertEqual(tasks[0].output, "Task output content")
        assembly = FinalAssembly.objects.get(project=project)
        self.assertIn("Final deliverable", assembly.final_output)
        self.assertEqual(assembly.completed_tasks, ["s1", "s2"])
        self.assertEqual(calls[0], "plan")
        self.assertEqual(calls[-1], "assembly")

    def test_invalid_plan_fails_project_without_empty_tasks(self):
        project = self.make_project()
        with patch("apps.projects.services._ai_call", return_value="not a json plan"):
            run_project(project.id)
        project.refresh_from_db()
        self.assertEqual(project.status, "failed")
        self.assertIn("valid plan", project.error_message)
        self.assertEqual(project.tasks.count(), 0)
        self.assertFalse(Project.objects.get(id=project.id).tasks.exists())

    def test_failed_task_exhausts_retries_and_marks_project_failed(self):
        project = self.make_project()
        project_task = ProjectTask.objects.create(
            project=project, step_id="s1", order=0, title="S1", max_retries=1
        )
        project.status = "running"
        project.save()
        calls = []
        with patch("apps.projects.services._ai_call", side_effect=self.fake_ai(calls, fail_task=True)):
            run_project(project.id)
        project.refresh_from_db()
        project_task.refresh_from_db()
        self.assertEqual(project_task.status, "failed")
        self.assertEqual(project_task.retry_count, 2)
        self.assertEqual(project.status, "failed")
        self.assertIn("failed", project.error_message.lower())

    def test_cancel_and_pause(self):
        project = self.make_project()
        pause_project(project)
        project.refresh_from_db()
        self.assertEqual(project.status, "paused")
        with patch("apps.projects.services._ai_call") as ai:
            run_project(project.id)
            ai.assert_not_called()
        cancel_project(project)
        project.refresh_from_db()
        self.assertEqual(project.status, "cancelled")


@override_settings(CELERY_TASK_ALWAYS_EAGER=False)
class ProjectAPITests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = AIProvider.objects.create(slug="openai2", name="OpenAI", provider_type="openai")
        cls.model = AIModel.objects.create(provider=cls.provider, model_id="gpt-4o-mini", display_name="GPT")
        cls.user = User.objects.create_user(email="api@test.com", username="api", password="StrongPass123!")
        cls.user.roles.add(Role.objects.get(name="user"))
        cls.other = User.objects.create_user(email="other2@test.com", username="other2", password="StrongPass123!")
        cls.key = UserAPIKey.objects.create(
            user=cls.user, provider=cls.provider, encrypted_key="x", status="valid", selected_model=cls.model
        )
        cls.plan = Plan.objects.create(
            name="Pro", slug="pro-test", price="29.00", duration_days=30,
            project_credits=2, active_projects_limit=1, is_active=True,
        )

    def test_create_project_consumes_credits_and_enforces_limit(self):
        Subscription.objects.create(
            user=self.user, plan=self.plan, status="active",
            project_credits_remaining=2,
            plan_snapshot={"active_projects_limit": 1}, expires_at=timezone.now() + timedelta(days=30),
        )
        self.client.force_authenticate(self.user)
        with patch("apps.projects.tasks.run_project_task.delay") as delay:
            res = self.client.post(
                "/api/projects/",
                {"prompt": "Build a calculator app in Python", "provider_key_id": self.key.id, "model_id": self.model.id},
                format="json",
            )
            self.assertEqual(res.status_code, 201, res.data)
            self.assertTrue(delay.called)
            sub = self.user.subscriptions.first()
            sub.refresh_from_db()
            self.assertEqual(sub.project_credits_remaining, 1)
            # Simulate the worker picking up the project so it becomes active.
            Project.objects.filter(id=res.data["id"]).update(status="running")
            # Active project limit is 1, so a second active project is rejected.
            res2 = self.client.post(
                "/api/projects/",
                {"prompt": "Build another app in Python", "provider_key_id": self.key.id, "model_id": self.model.id},
                format="json",
            )
            self.assertEqual(res2.status_code, 400)
            sub.refresh_from_db()
            self.assertEqual(sub.project_credits_remaining, 1)

    def test_project_isolation_and_dashboard(self):
        project = Project.objects.create(user=self.user, title="Mine", original_prompt="prompt", api_key=self.key, model=self.model, provider=self.provider)
        Project.objects.create(user=self.other, title="Theirs", original_prompt="prompt2", api_key=self.key, model=self.model, provider=self.provider)
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get(f"/api/projects/{project.id}/").status_code, 200)
        other_project = Project.objects.get(title="Theirs")
        self.assertEqual(self.client.get(f"/api/projects/{other_project.id}/").status_code, 404)
        res = self.client.get("/api/projects/dashboard/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["stats"]["total"], 1)
        self.assertEqual(len(res.data["recent_projects"]), 1)

    def test_project_requires_valid_key_and_model(self):
        self.client.force_authenticate(self.user)
        from apps.ai_providers.models import UserAPIKey

        UserAPIKey.objects.filter(user=self.user).delete()
        res = self.client.post("/api/projects/", {"prompt": "Build something useful here"}, format="json")
        self.assertEqual(res.status_code, 400)
        # Too-short prompt is rejected
        self.client.force_authenticate(self.user)
        res = self.client.post("/api/projects/", {"prompt": "hi"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_retry_failed_resets_tasks(self):
        project = Project.objects.create(user=self.user, title="Mine", original_prompt="prompt", api_key=self.key, model=self.model, provider=self.provider, status="failed")
        ProjectTask.objects.create(project=project, step_id="s1", title="S1", status="failed", error="x")
        self.client.force_authenticate(self.user)
        with patch("apps.projects.tasks.run_project_task.delay") as delay:
            res = self.client.post(f"/api/projects/{project.id}/retry_failed/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["count"], 1)
        self.assertTrue(delay.called)
        project.refresh_from_db()
        self.assertEqual(project.status, "running")
        self.assertEqual(project.tasks.first().status, "pending")

    def test_admin_tasks_requires_permission(self):
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get("/api/projects/admin/tasks/").status_code, 403)
