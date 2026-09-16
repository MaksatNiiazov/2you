from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import Business, Store
from pos.models import CashDeskSession


class LogoutCashDeskTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="cashier",
            password="pass12345",
        )
        self.other_user = get_user_model().objects.create_user(
            username="cashier_other",
            password="pass12345",
        )
        self.business = Business.objects.create(name="Biz")
        self.store = Store.objects.create(business=self.business, name="Store A")
        self.other_store = Store.objects.create(business=self.business, name="Store B")

    def test_logout_closes_current_user_open_cashdesk(self):
        session = CashDeskSession.objects.create(
            store=self.store,
            opened_by=self.user,
            status=CashDeskSession.Status.OPEN,
        )
        self.client.force_login(self.user)

        response = self.client.post(reverse("logout"))

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("login"))
        session.refresh_from_db()
        self.assertEqual(session.status, CashDeskSession.Status.CLOSED)
        self.assertEqual(session.closed_by_id, self.user.id)
        self.assertIsNotNone(session.closed_at)

    def test_logout_does_not_close_other_users_open_cashdesk(self):
        my_session = CashDeskSession.objects.create(
            store=self.store,
            opened_by=self.user,
            status=CashDeskSession.Status.OPEN,
        )
        other_session = CashDeskSession.objects.create(
            store=self.other_store,
            opened_by=self.other_user,
            status=CashDeskSession.Status.OPEN,
        )
        self.client.force_login(self.user)

        self.client.post(reverse("logout"))

        my_session.refresh_from_db()
        other_session.refresh_from_db()
        self.assertEqual(my_session.status, CashDeskSession.Status.CLOSED)
        self.assertEqual(other_session.status, CashDeskSession.Status.OPEN)

    def test_get_logout_is_rejected_without_closing_shift(self):
        session = CashDeskSession.objects.create(store=self.store, opened_by=self.user)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        session.refresh_from_db()
        self.assertEqual(session.status, CashDeskSession.Status.OPEN)
        self.assertIn("_auth_user_id", self.client.session)

    def test_logout_without_store_selection_for_multiple_stores(self):
        from accounts.models import EmployeeProfile
        EmployeeProfile.objects.create(user=self.user, business=self.business)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"))

    def test_login_bypasses_store_selection_middleware(self):
        from accounts.models import EmployeeProfile
        EmployeeProfile.objects.create(user=self.user, business=self.business)
        self.client.force_login(self.user)
        response = self.client.get(reverse("login"))
        self.assertEqual(response.url, "/")

    def test_logout_requires_csrf(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse("logout")).status_code, 403)
        self.assertIn("_auth_user_id", client.session)
