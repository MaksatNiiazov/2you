from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.test import TestCase
from django.urls import reverse

from accounts.models import EmployeeProfile
from accounts.services import bootstrap_first_superuser, get_cashiers_for_store, get_role_permissions
from accounts.permissions import OwnershipMode, ReportScope
from audit.models import AuditLog
from core.models import Business, Store


class EmployeeProfileAdminTests(TestCase):
    def setUp(self):
        self.User = get_user_model()
        self.admin = self.User.objects.create_superuser(
            username="admin-test",
            password="Strong-Admin-Test-2026!",
            email="",
        )
        self.business = Business.objects.create(name="Admin business")
        self.store = Store.objects.create(business=self.business, name="Main store")
        self.client.force_login(self.admin)

    def test_admin_add_creates_a_cashier_with_store_role_and_hashed_pin(self):
        response = self.client.post(
            reverse("admin:accounts_employeeprofile_add"),
            {
                "business": self.business.pk,
                "username": "new-cashier",
                "first_name": "Анна",
                "last_name": "Кассирова",
                "email": "cashier@example.test",
                "password": "",
                "cashier_pin": "4826",
                "default_store": self.store.pk,
                "stores": [self.store.pk],
                "telegram_chat_id": "",
                "is_active": "on",
                "_save": "Сохранить",
            },
        )

        self.assertEqual(response.status_code, 302)
        cashier = self.User.objects.get(username="new-cashier")
        profile = EmployeeProfile.objects.get(user=cashier, business=self.business)
        self.assertFalse(cashier.has_usable_password())
        self.assertEqual(profile.default_store, self.store)
        self.assertEqual(list(profile.stores.all()), [self.store])
        self.assertTrue(check_password("4826", profile.cashier_pin_hash))
        self.assertNotEqual(profile.cashier_pin_hash, "4826")
        self.assertEqual(list(get_cashiers_for_store(self.store)), [profile])
        self.assertTrue(profile.user.user_roles.filter(role__name="Cashier", business=self.business).exists())
        self.assertTrue(AuditLog.objects.filter(action="employee.cashier_pin.set", actor=self.admin).exists())

    def test_admin_can_create_password_login_without_a_pin(self):
        response = self.client.post(
            reverse("admin:accounts_employeeprofile_add"),
            {
                "business": self.business.pk,
                "username": "staff-two",
                "first_name": "Павел",
                "last_name": "Кассир",
                "email": "",
                "password": "Retail-Strong-2026!Blue",
                "cashier_pin": "",
                "default_store": self.store.pk,
                "stores": [self.store.pk],
                "telegram_chat_id": "",
                "is_active": "on",
                "_save": "Сохранить",
            },
        )

        self.assertEqual(response.status_code, 302)
        cashier = self.User.objects.get(username="staff-two")
        profile = EmployeeProfile.objects.get(user=cashier, business=self.business)
        self.assertTrue(cashier.check_password("Retail-Strong-2026!Blue"))
        self.assertEqual(profile.cashier_pin_hash, "")

    def test_admin_requires_exactly_one_login_credential(self):
        add_url = reverse("admin:accounts_employeeprofile_add")
        base_data = {
            "business": self.business.pk,
            "first_name": "",
            "last_name": "",
            "email": "",
            "default_store": self.store.pk,
            "stores": [self.store.pk],
            "telegram_chat_id": "",
            "is_active": "on",
        }
        for username, password, pin in (
            ("both-methods", "Cashier-Strong-Password-2026!", "4826"),
            ("no-method", "", ""),
        ):
            with self.subTest(username=username):
                response = self.client.post(
                    add_url,
                    {**base_data, "username": username, "password": password, "cashier_pin": pin},
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(self.User.objects.filter(username=username).exists())

    def test_admin_can_change_or_remove_cashier_pin_without_exposing_hash(self):
        from accounts.services import create_employee_profile, set_employee_cashier_pin

        cashier = self.User.objects.create_user(username="cashier-edit", password="test-password")
        profile = create_employee_profile(
            user=cashier,
            business=self.business,
            default_store=self.store,
            actor=self.admin,
        )
        profile.stores.add(self.store)
        set_employee_cashier_pin(profile=profile, pin="1234", actor=self.admin)
        profile.refresh_from_db()

        change_url = reverse("admin:accounts_employeeprofile_change", args=[profile.pk])
        page = self.client.get(change_url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, profile.cashier_pin_hash)

        response = self.client.post(
            change_url,
            {
                "default_store": self.store.pk,
                "stores": [self.store.pk],
                "roles": [],
                "telegram_chat_id": "",
                "is_active": "on",
                "cashier_pin": "5678",
                "_save": "Сохранить",
            },
        )
        self.assertEqual(response.status_code, 302)
        profile.refresh_from_db()
        self.assertTrue(check_password("5678", profile.cashier_pin_hash))

        response = self.client.post(
            change_url,
            {
                "default_store": self.store.pk,
                "stores": [self.store.pk],
                "roles": [],
                "telegram_chat_id": "",
                "is_active": "on",
                "remove_cashier_pin": "on",
                "_save": "Сохранить",
            },
        )
        self.assertEqual(response.status_code, 302)
        profile.refresh_from_db()
        self.assertEqual(profile.cashier_pin_hash, "")

    def test_employee_list_shows_roles_store_access_and_pin_status(self):
        cashier = self.User.objects.create_user(username="list-cashier", password="irrelevant")
        profile = EmployeeProfile.objects.create(
            user=cashier,
            business=self.business,
            default_store=self.store,
            cashier_pin_hash="hashed-pin-placeholder",
        )
        profile.stores.add(self.store)

        response = self.client.get(reverse("admin:accounts_employeeprofile_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "list-cashier")
        self.assertContains(response, "Магазин по умолчанию")
        self.assertContains(response, "Доступ к магазинам")
        self.assertContains(response, "PIN настроен")


class BootstrapSuperuserTests(TestCase):
    def test_bootstrap_creates_audited_staff_superuser_only_once(self):
        user = bootstrap_first_superuser(
            username="first-admin",
            email="",
            password="Initial-Admin-Password-2026!",
            first_name="Владелец",
        )
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.check_password("Initial-Admin-Password-2026!"))
        self.assertTrue(AuditLog.objects.filter(action="user.superuser.bootstrap", actor=user).exists())
        with self.assertRaisesMessage(ValueError, "A superuser already exists"):
            bootstrap_first_superuser(
                username="second-admin",
                email="",
                password="Another-Admin-Password-2026!",
            )
        self.assertFalse(get_user_model().objects.filter(username="second-admin").exists())


class RoleAdminTests(TestCase):
    def setUp(self):
        self.User = get_user_model()
        self.admin = self.User.objects.create_superuser(
            username="role-admin-test",
            password="Strong-Admin-Test-2026!",
            email="",
        )
        self.business = Business.objects.create(name="Role admin business")
        self.client.force_login(self.admin)

    def test_role_form_shows_capabilities_in_russian_groups(self):
        response = self.client.get(reverse("admin:accounts_role_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Управление доступом")
        self.assertContains(response, "Частичный возврат")
        self.assertContains(response, "Просмотр остатков")
        self.assertContains(response, "Дополнительные возможности")
        self.assertRegex(response.content.decode(), r"accounts/role_admin(?:\.[0-9a-f]+)?\.js")
        self.assertNotContains(response, 'name="permissions"')

    def test_role_admin_saves_selected_capabilities_through_services(self):
        response = self.client.post(
            reverse("admin:accounts_role_add"),
            {
                "business": self.business.pk,
                "name": "Старший кассир",
                "description": "Работа с кассой и возвратами",
                "is_active": "on",
                "ownership_mode": OwnershipMode.OWNED_ONLY,
                "report_scope": ReportScope.STORE_ONLY,
                "cap__pos__sell": "on",
                "cap__pos__shift": "on",
                "act__pos__refunds__partial": "on",
                "act__catalog__owner__assign": "on",
                "_save": "Сохранить",
            },
        )

        self.assertEqual(response.status_code, 302)
        from accounts.models import Role

        role = Role.objects.get(business=self.business, name="Старший кассир")
        codes = set(get_role_permissions(role))
        self.assertTrue({
            "pos.sale.create",
            "pos.cashdesk.open",
            "pos.cashdesk.close",
            "pos.refund.partial",
            "catalog.owner.assign",
            "catalog.owner.view",
        }.issubset(codes))
        self.assertTrue(role.can_assign_product_owner)
        self.assertEqual(role.description, "Работа с кассой и возвратами")

        response = self.client.post(
            reverse("admin:accounts_role_change", args=[role.pk]),
            {
                "name": "Кассир",
                "description": "Только продажи",
                "is_active": "on",
                "ownership_mode": OwnershipMode.OWNED_ONLY,
                "report_scope": ReportScope.STORE_ONLY,
                "cap__pos__sell": "on",
                "_save": "Сохранить",
            },
        )

        self.assertEqual(response.status_code, 302)
        role.refresh_from_db()
        codes = set(get_role_permissions(role))
        self.assertEqual(role.name, "Кассир")
        self.assertEqual(codes, {"pos.sale.create"})
        self.assertFalse(role.can_assign_product_owner)

    def test_all_store_report_access_requires_permission_for_non_superuser(self):
        from accounts.admin import RoleAdminForm

        cashier = self.User.objects.create_user(username="role-editor", password="irrelevant")
        form_data = {
            "business": self.business.pk,
            "name": "Неуполномоченная роль",
            "description": "",
            "is_active": "on",
            "ownership_mode": OwnershipMode.OWNED_ONLY,
            "report_scope": ReportScope.ALL_STORES,
        }
        request = type("Request", (), {"user": cashier})()
        form_class = type("RoleFormWithRequest", (RoleAdminForm,), {"admin_request": request})
        form = form_class(data=form_data)

        self.assertFalse(form.is_valid())
        self.assertIn("report_scope", form.errors)

    def test_admin_dashboard_offers_access_control_shortcuts(self):
        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Добавить кассира")
        self.assertContains(response, "Роли и возможности")
