"""Explicit, local-only demo initialization through domain services."""
import os
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from accounts.services import create_user_account, seed_roles
from audit.services import log_action
from catalog.services import create_color, create_product, create_size, create_variant
from core.models import Business
from core.services import create_business, create_store
from inventory.services import adjust_stock


@transaction.atomic
def initialize_demo():
    if not settings.DEBUG or settings.DB_ENGINE != "sqlite":
        raise ValueError("Демо разрешено только при DJANGO_DEBUG=1 и DB_ENGINE=sqlite.")
    password = os.getenv("DEMO_PASSWORD", "")
    if len(password) < 12:
        raise ValueError("Задайте DEMO_PASSWORD длиной не менее 12 символов в .env.")
    if Business.objects.filter(name="2YOU · Демо").exists():
        return False
    if get_user_model().objects.filter(username="demo").exists():
        raise ValueError("Пользователь demo уже существует; существующая учётная запись не изменена.")
    user = create_user_account(username="demo", email="", password=password, first_name="Демо", actor=None)
    user.is_staff = True
    user.is_superuser = True
    user.save(update_fields=["is_staff", "is_superuser"])
    log_action(user, "demo.initialize", user, after={"local_demo": True})
    business = create_business(name="2YOU · Демо", actor=user)
    store, warehouse = create_store(business=business, name="Центральный", address="Бишкек · демонстрационный магазин", actor=user)
    seed_roles(business=business, actor=user)
    size = create_size(business=business, name="M", actor=user)
    colors = [create_color(business=business, name=name, actor=user) for name in ("Молочный", "Графит", "Оливковый")]
    products = [
        ("Футболка Essential", "1490", "620", 24),
        ("Рубашка Oxford", "3290", "1450", 12),
        ("Джинсы Straight", "4590", "2100", 8),
        ("Свитшот Everyday", "2990", "1300", 2),
        ("Брюки Classic", "3890", "1750", 3),
        ("Кардиган Soft", "4990", "2400", 0),
    ]
    for index, (name, sell, cost, quantity) in enumerate(products):
        product = create_product(business=business, name=name, owner_admin=user, actor=user)
        variant = create_variant(store=store, product=product, color=colors[index % len(colors)], size=size,
                                 sell_price=Decimal(sell), purchase_price=Decimal(cost), actor=user)
        adjust_stock(variant=variant, store=store, warehouse=warehouse, new_qty=quantity, actor=user, reason="Начальный остаток демо")
    return True
