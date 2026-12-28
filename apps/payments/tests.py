from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from apps.accounts.models import Role
from apps.notifications.models import Notification
from apps.subscriptions.models import Plan, Subscription

from .models import PaymentRequest

User = get_user_model()


class PaymentTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.plan = Plan.objects.create(
            name="Pro", slug="pro-pay", price="29.00", currency="USD", duration_days=30,
            project_credits=10, active_projects_limit=3, is_active=True,
        )
        cls.user = User.objects.create_user(email="pay@test.com", username="pay", password="StrongPass123!")
        cls.user.roles.add(Role.objects.get(name="user"))
        cls.admin = User.objects.create_user(email="payadmin@test.com", username="payadmin", password="StrongPass123!")
        cls.admin.roles.add(Role.objects.get(name="admin"))
        cls.support = User.objects.create_user(email="paysupport@test.com", username="paysupport", password="StrongPass123!")
        cls.support.roles.add(Role.objects.get(name="support"))

    def _create_payment(self):
        self.client.force_authenticate(self.user)
        res = self.client.post(
            "/api/payments/",
            {"plan": self.plan.id, "payment_method": "card", "transaction_ref": "TX1", "amount": "0.01"},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def test_amount_is_taken_from_plan_server_side(self):
        data = self._create_payment()
        payment = PaymentRequest.objects.get(id=data["id"])
        self.assertEqual(str(payment.amount), "29.00")
        self.assertEqual(payment.currency, "USD")
        self.assertEqual(payment.status, "pending")

    def test_receipt_validation(self):
        self.client.force_authenticate(self.user)
        bad = SimpleUploadedFile("evil.exe", b"not a receipt", content_type="application/octet-stream")
        res = self.client.post(
            "/api/payments/", {"plan": self.plan.id, "receipt": bad}, format="multipart"
        )
        self.assertEqual(res.status_code, 400)
        good = SimpleUploadedFile("receipt.png", b"\x89PNG\r\n\x1a\n" + b"0" * 50, content_type="image/png")
        res2 = self.client.post(
            "/api/payments/", {"plan": self.plan.id, "receipt": good}, format="multipart"
        )
        self.assertEqual(res2.status_code, 201, res2.data)

    def test_approve_is_atomic_and_single_use(self):
        data = self._create_payment()
        self.client.force_authenticate(self.admin)
        res = self.client.post(f"/api/payments/{data['id']}/approve/", {"duration_days": 60}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        sub = Subscription.objects.get(id=res.data["subscription_id"])
        self.assertEqual(sub.status, "active")
        self.assertEqual(sub.plan_id, self.plan.id)
        self.assertEqual(sub.project_credits_remaining, 10)
        self.assertEqual(sub.plan_snapshot["duration_days"], 60)
        self.assertTrue(Notification.objects.filter(user=self.user, type="payment").exists())
        # second approval must fail and must not create another subscription
        res2 = self.client.post(f"/api/payments/{data['id']}/approve/")
        self.assertEqual(res2.status_code, 400)
        self.assertEqual(Subscription.objects.filter(user=self.user).count(), 1)

    def test_support_can_review_and_reject_with_reason(self):
        data = self._create_payment()
        self.client.force_authenticate(self.support)
        res = self.client.post(f"/api/payments/{data['id']}/reject/", {"reason": "Receipt unreadable"}, format="json")
        self.assertEqual(res.status_code, 200)
        payment = PaymentRequest.objects.get(id=data["id"])
        self.assertEqual(payment.status, "rejected")
        self.assertEqual(payment.rejection_reason, "Receipt unreadable")
        self.assertTrue(Notification.objects.filter(user=self.user, title="Payment rejected").exists())

    def test_user_cannot_approve_or_see_others_payments(self):
        data = self._create_payment()
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.post(f"/api/payments/{data['id']}/approve/").status_code, 403)
        other = User.objects.create_user(email="otherpay@test.com", username="otherpay", password="StrongPass123!")
        other_payment = PaymentRequest.objects.create(user=other, plan=self.plan, amount=self.plan.price)
        self.assertEqual(self.client.get(f"/api/payments/{other_payment.id}/").status_code, 404)
