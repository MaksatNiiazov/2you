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

        response = self.client.get(reverse("logout"))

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

        self.client.get(reverse("logout"))

        my_session.refresh_from_db()
        other_session.refresh_from_db()
        self.assertEqual(my_session.status, CashDeskSession.Status.CLOSED)
        self.assertEqual(other_session.status, CashDeskSession.Status.OPEN)
