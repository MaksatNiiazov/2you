from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import EmployeeProfile, Permission
from accounts.services import (
    create_role,
    get_user_role_policy,
    normalize_permission_codes,
    seed_permissions,
    set_role_permissions,
    set_user_roles,
)
from core.models import Business, Store


class RbacEnforcementTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="rbac-user", password="pass12345")
        self.business = Business.objects.create(name="RBAC Biz")
        self.store = Store.objects.create(business=self.business, name="RBAC Store")
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            business=self.business,
            default_store=self.store,
            is_active=True,
        )
        self.profile.stores.add(self.store)
        seed_permissions()

        self.client.force_login(self.user)
        session = self.client.session
        session["active_store_id"] = self.store.id
        session.save()

    def _assign_permissions(self, *codes):
        role = create_role(
            business=self.business,
            name=f"Role {self.business.roles.count() + 1}",
        )
        permissions = Permission.objects.filter(code__in=codes)
        set_role_permissions(role=role, permissions=permissions)
        set_user_roles(user=self.user, business=self.business, roles=[role])
        return role

    def test_catalog_create_does_not_grant_catalog_edit(self):
        normalized = normalize_permission_codes(["catalog.product.create"])
        self.assertIn("catalog.product.create", normalized)
        self.assertNotIn("catalog.product.edit", normalized)

    def test_catalog_owner_assign_implies_owner_view(self):
        normalized = normalize_permission_codes(["catalog.owner.assign"])
        self.assertIn("catalog.owner.assign", normalized)
        self.assertIn("catalog.owner.view", normalized)

    def test_policy_allows_owner_view_without_owner_assign(self):
        self._assign_permissions("catalog.owner.view")
        policy = get_user_role_policy(self.user, self.business)
        self.assertTrue(policy["can_view_product_owner"])
        self.assertFalse(policy["can_assign_product_owner"])

    def test_reports_home_requires_reports_view_permission(self):
        response = self.client.get(reverse("reports:home"))
        self.assertEqual(response.status_code, 403)

    def test_profit_report_requires_purchase_price_permission(self):
        self._assign_permissions("reports.view")
        response = self.client.get(reverse("reports:profit"))
        self.assertEqual(response.status_code, 403)

        self._assign_permissions("reports.view", "catalog.purchase_price.view")
        response = self.client.get(reverse("reports:profit"))
        self.assertEqual(response.status_code, 200)
