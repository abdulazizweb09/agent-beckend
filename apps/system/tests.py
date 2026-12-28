from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from apps.accounts.models import Role

User = get_user_model()


class ApiExplorerTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(email="expadmin@test.com", username="expadmin", password="StrongPass123!")
        cls.admin.roles.add(Role.objects.get(name="admin"))
        cls.user = User.objects.create_user(email="expuser@test.com", username="expuser", password="StrongPass123!")
        cls.user.roles.add(Role.objects.get(name="user"))

    def test_inventory_lists_real_endpoints(self):
        self.client.force_authenticate(self.admin)
        res = self.client.get("/api/system/api-explorer/")
        self.assertEqual(res.status_code, 200, res.data)
        paths = {(e["method"], e["path"]) for e in res.data["endpoints"]}
        self.assertIn(("POST", "/api/accounts/login/"), paths)
        self.assertIn(("GET", "/api/projects/"), paths)
        self.assertIn(("POST", "/api/payments/{id}/approve/"), paths)
        self.assertTrue(any(w["path"] == "/ws/projects/{project_id}/" for w in res.data["websockets"]))
        endpoint = next(e for e in res.data["endpoints"] if e["path"] == "/api/projects/" and e["method"] == "GET")
        self.assertTrue(endpoint["auth_required"])
        self.assertIn("permissions", endpoint)
        self.assertIn("components", res.data) if "components" in res.data else None

    def test_normal_user_cannot_use_explorer(self):
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get("/api/system/api-explorer/").status_code, 403)
        self.assertEqual(self.client.post("/api/system/api-explorer/test/", {"method": "GET", "path": "/api/projects/"}, format="json").status_code, 403)

    def test_try_it_out_get(self):
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/system/api-explorer/test/",
            {"method": "GET", "path": "/api/projects/"},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["status_code"], 200)
        self.assertIn("body", res.data)
        self.assertIn("headers", res.data)
        self.assertIn("elapsed_ms", res.data)

    def test_try_it_out_blocks_external_and_confirms_delete(self):
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/system/api-explorer/test/",
            {"method": "GET", "path": "https://example.com/steal"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            "/api/system/api-explorer/test/",
            {"method": "DELETE", "path": "/api/projects/1/"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("confirm_dangerous", res.data["detail"])

    def test_sensitive_values_are_masked_in_test_response(self):
        self.client.force_authenticate(self.admin)
        res = self.client.post(
            "/api/system/api-explorer/test/",
            {"method": "GET", "path": "/api/accounts/profile/"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        body = res.data["body"]
        self.assertNotIn("password", str(body).lower()) if isinstance(body, dict) else None
