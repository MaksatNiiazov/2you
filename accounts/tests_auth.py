from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import EmployeeProfile
from accounts.services import set_employee_cashier_pin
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


class CashierPinLoginTests(TestCase):
    def setUp(self):
        self.cashier = get_user_model().objects.create_superuser(
            username="cashier_pin",
            password="password123",
            email="",
            first_name="Анна",
            last_name="Кассирова",
        )
        self.business = Business.objects.create(name="PIN business")
        self.store = Store.objects.create(business=self.business, name="PIN store")
        self.profile = EmployeeProfile.objects.create(
            user=self.cashier,
            business=self.business,
            default_store=self.store,
        )
        self.profile.stores.add(self.store)
        set_employee_cashier_pin(profile=self.profile, pin="4826", actor=self.cashier)

    def test_pin_login_authenticates_selected_employee_and_store(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, "Выберите себя")
        self.assertContains(page, "Анна Кассирова")

        response = self.client.post(
            reverse("login"),
            {
                "login_method": "pin",
                "store_id": self.store.pk,
                "profile_id": self.profile.pk,
                "cashier_pin": "4826",
                "next": "/",
            },
        )

        self.assertRedirects(response, "/")
        self.assertEqual(self.client.session["_auth_user_id"], str(self.cashier.pk))
        self.assertEqual(self.client.session["active_store_id"], self.store.pk)
        self.assertEqual(self.client.session["pin_authenticated_user_id"], self.cashier.pk)

    def test_invalid_pin_does_not_log_in_and_records_failed_attempt(self):
        response = self.client.post(
            reverse("login"),
            {
                "login_method": "pin",
                "store_id": self.store.pk,
                "profile_id": self.profile.pk,
                "cashier_pin": "0000",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Не удалось войти")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.cashier_pin_failed_attempts, 1)

    def test_password_login_remains_available(self):
        response = self.client.post(
            reverse("login"),
            {
                "login_method": "password",
                "username": "cashier_pin",
                "password": "password123",
            },
        )

        self.assertRedirects(response, "/")
        self.assertEqual(self.client.session["_auth_user_id"], str(self.cashier.pk))
        self.assertNotIn("pin_authenticated_user_id", self.client.session)
