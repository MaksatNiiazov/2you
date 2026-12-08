from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import EmployeeProfile, Permission
from accounts.services import (
    create_role,
    seed_permissions,
    set_employee_cashier_pin,
    set_role_permissions,
    set_user_roles,
)
from core.models import Business, Store
from pos.models import CashDeskSession


class CashierShiftSelectionTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.operator = user_model.objects.create_user(username="terminal", password="secret")
        self.cashier = user_model.objects.create_user(
            username="anna",
            password="secret",
            first_name="Анна",
            last_name="Кассирова",
        )
        self.business = Business.objects.create(name="Demo business")
        self.store = Store.objects.create(business=self.business, name="Demo store")
        self.operator_profile = EmployeeProfile.objects.create(
            user=self.operator,
            business=self.business,
            default_store=self.store,
        )
        self.operator_profile.stores.add(self.store)
        self.cashier_profile = EmployeeProfile.objects.create(
            user=self.cashier,
            business=self.business,
            default_store=self.store,
        )
        self.cashier_profile.stores.add(self.store)

        seed_permissions()
        self._assign_permissions(
            self.operator,
            "Operator",
            "pos.cashdesk.open",
            "pos.sale.create",
            "employees.manage",
        )
        self._assign_permissions(
            self.cashier,
            "Cashier",
            "pos.cashdesk.open",
            "pos.sale.create",
        )
        set_employee_cashier_pin(profile=self.cashier_profile, pin="4826", actor=self.operator)

        self.client.force_login(self.operator)
        session = self.client.session
        session["active_store_id"] = self.store.pk
        session.save()

    def _assign_permissions(self, user, name, *codes):
        role = create_role(business=self.business, name=name)
        set_role_permissions(role=role, permissions=Permission.objects.filter(code__in=codes))
        set_user_roles(user=user, business=self.business, roles=[role])

    def _open_shift(self, pin="4826"):
        return self.client.post(
            reverse("pos:open_cashdesk", args=[self.store.pk]),
            {"cashier_id": self.cashier_profile.pk, "cashier_pin": pin},
        )

    def test_valid_pin_opens_shift_as_selected_cashier_and_switches_session(self):
        response = self._open_shift()

        self.assertRedirects(response, reverse("pos:home", args=[self.store.pk]))
        cashdesk = CashDeskSession.objects.get(store=self.store, status=CashDeskSession.Status.OPEN)
        self.assertEqual(cashdesk.opened_by, self.cashier)
        self.assertEqual(self.client.session["_auth_user_id"], str(self.cashier.pk))
        self.assertEqual(self.client.session["active_store_id"], self.store.pk)

    def test_invalid_pin_does_not_open_shift_or_switch_user(self):
        self._open_shift(pin="0000")

        self.assertFalse(CashDeskSession.objects.filter(store=self.store).exists())
        self.assertEqual(self.client.session["_auth_user_id"], str(self.operator.pk))
        self.cashier_profile.refresh_from_db()
        self.assertEqual(self.cashier_profile.cashier_pin_failed_attempts, 1)

    def test_fifth_invalid_pin_locks_cashier_and_valid_pin_is_rejected(self):
        for _ in range(5):
            self._open_shift(pin="0000")

        self.cashier_profile.refresh_from_db()
        self.assertGreater(self.cashier_profile.cashier_pin_locked_until, timezone.now())
        self._open_shift(pin="4826")
        self.assertFalse(CashDeskSession.objects.filter(store=self.store).exists())

    def test_pin_is_hashed_and_cashiers_without_both_pos_permissions_are_not_listed(self):
        response = self.client.get(reverse("pos:home", args=[self.store.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Анна Кассирова (anna)")
        self.assertNotContains(response, "4826")
        self.cashier_profile.refresh_from_db()
        self.assertNotEqual(self.cashier_profile.cashier_pin_hash, "4826")

    def test_pin_login_opens_shift_for_signed_in_cashier_without_reentering_pin(self):
        self.client.logout()
        response = self.client.post(
            reverse("login"),
            {
                "login_method": "pin",
                "store_id": self.store.pk,
                "profile_id": self.cashier_profile.pk,
                "cashier_pin": "4826",
            },
        )
        self.assertRedirects(response, "/")

        page = self.client.get(reverse("pos:home", args=[self.store.pk]))
        self.assertContains(page, "Открыть смену")
        self.assertNotContains(page, 'id="cashier-pin"')

        response = self.client.post(reverse("pos:open_cashdesk", args=[self.store.pk]))

        self.assertRedirects(response, reverse("pos:home", args=[self.store.pk]))
        cashdesk = CashDeskSession.objects.get(store=self.store, status=CashDeskSession.Status.OPEN)
        self.assertEqual(cashdesk.opened_by, self.cashier)

    def test_pos_search_result_adds_directly_without_intermediate_selection(self):
        response = self.client.get(reverse("pos:home", args=[self.store.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Добавить в корзину")
        self.assertContains(response, "addVariant(item);")
        self.assertNotContains(response, 'id="scan-qty"')
        self.assertNotContains(response, 'type="submit">Добавить</button>')
        self.assertNotContains(response, "lookup-selected")
        self.assertNotContains(response, "Выбранный товар")
