PERMISSIONS = {
    # POS
    "pos.cashdesk.open": ("pos", "open_shift"),
    "pos.cashdesk.close": ("pos", "close_shift"),
    "pos.sale.create": ("pos", "sell"),
    "pos.discount.apply": ("pos", "apply_discounts"),
    "pos.refund.create": ("pos", "refund"),
    "pos.refund.partial": ("pos", "refund_partial"),
    "pos.refund.full": ("pos", "refund_full"),
    "pos.cancel.create": ("pos", "cancel_receipt"),
    "pos.history.view": ("pos", "cash_history_view"),
    "pos.history.view_all": ("pos", "cash_history_view_all"),
    # Warehouse / Inventory
    "warehouse.view": ("warehouse", "view_stock"),
    "warehouse.writeoff": ("warehouse", "write_off"),
    "warehouse.transfer": ("warehouse", "transfer_between_stores"),
    "inventory.session.start": ("warehouse", "run_inventory"),
    "inventory.session.submit": ("warehouse", "submit_inventory"),
    "inventory.session.accept": ("warehouse", "accept_inventory_results"),
    "inventory.session.reject": ("warehouse", "reject_inventory_results"),
    # Catalog / Prices / Ownership
    "catalog.product.manage": ("catalog", "manage_products"),
    "catalog.product.create": ("catalog", "create_products"),
    "catalog.product.edit": ("catalog", "edit_products"),
    "catalog.variant.manage": ("catalog", "manage_variants"),
    "catalog.price.manage": ("catalog", "print_labels"),
    "catalog.image.manage": ("catalog", "manage_images"),
    "catalog.purchase_price.view": ("catalog", "view_purchase_price"),
    "catalog.purchase_price.edit": ("catalog", "edit_purchase_price"),
    "catalog.owner.view": ("catalog", "view_owner"),
    "catalog.owner.assign": ("catalog", "assign_owner"),
    # Purchasing
    "purchasing.shipment.create": ("purchasing", "create_shipments"),
    "purchasing.shipment.confirm": ("purchasing", "confirm_shipments"),
    # Reports
    "reports.view": ("reports", "view"),
    "reports.export": ("reports", "export"),
    "reports.scope.all_stores": ("reports", "all_stores_scope"),
    # Administration
    "stores.manage": ("administration", "manage_stores"),
    "employees.manage": ("administration", "manage_employees"),
    "users.manage": ("administration", "manage_users"),
    "roles.manage": ("administration", "manage_roles"),
    "admin.access": ("administration", "admin_access"),
    # Notifications
    "notifications.receive_all_sales": ("notifications", "receive_all_sales"),
}

# Alias map to support unified permission checks from UI/service code while preserving
# backward compatibility with legacy checks.
PERMISSION_ALIASES = {
    "pos.open_shift": ("pos.cashdesk.open",),
    "pos.close_shift": ("pos.cashdesk.close",),
    "pos.sell": ("pos.sale.create",),
    "pos.apply_discounts": ("pos.discount.apply",),
    "pos.refund": ("pos.refund.create", "pos.refund.partial", "pos.refund.full"),
    "pos.refund.partial": ("pos.refund.partial", "pos.refund.create"),
    "pos.refund.full": ("pos.refund.full", "pos.refund.create"),
    "pos.cancel_receipt": ("pos.cancel.create",),
    "pos.cash_history.view": ("pos.history.view", "pos.history.view_all"),
    "pos.cash_history.view_all": ("pos.history.view_all",),
    "warehouse.view_stock": ("warehouse.view",),
    "warehouse.write_off": ("warehouse.writeoff",),
    "warehouse.transfer_between_stores": ("warehouse.transfer",),
    "warehouse.run_inventory": ("inventory.session.start",),
    "warehouse.accept_inventory_results": ("inventory.session.accept",),
    "catalog.create_products": ("catalog.product.create", "catalog.product.manage"),
    "catalog.edit_products": ("catalog.product.edit", "catalog.product.manage"),
    "catalog.print_labels": ("catalog.price.manage",),
    "catalog.view_purchase_price": ("catalog.purchase_price.view", "catalog.purchase_price.edit"),
    "catalog.edit_purchase_price": ("catalog.purchase_price.edit",),
    "catalog.view_owner": ("catalog.owner.view", "catalog.owner.assign"),
    "catalog.assign_owner": ("catalog.owner.assign",),
    "purchasing.create_shipments": ("purchasing.shipment.create",),
    "purchasing.confirm_shipments": ("purchasing.shipment.confirm",),
    "reports.view": ("reports.view",),
    "reports.export": ("reports.export",),
    "reports.all_stores_scope": ("reports.scope.all_stores",),
    "administration.manage_roles": ("roles.manage",),
}

PERMISSION_GROUPS = [
    {
        "key": "pos",
        "title": "POS",
        "capabilities": [
            {
                "key": "sell",
                "title": "Продажи",
                "description": "Продажа товаров и оформление чеков.",
                "permission_codes": ("pos.sale.create",),
                "actions": [],
            },
            {
                "key": "discounts",
                "title": "Скидки",
                "description": "Применение скидок в кассе.",
                "permission_codes": ("pos.discount.apply",),
                "actions": [],
            },
            {
                "key": "refunds",
                "title": "Возвраты",
                "description": "Операции возврата по чекам.",
                "permission_codes": ("pos.refund.create",),
                "actions": [
                    {
                        "key": "partial",
                        "title": "Частичный возврат",
                        "permission_code": "pos.refund.partial",
                    },
                    {
                        "key": "full",
                        "title": "Полный возврат",
                        "permission_code": "pos.refund.full",
                    },
                ],
            },
            {
                "key": "cancel",
                "title": "Отмена чека",
                "description": "Полная отмена чека.",
                "permission_codes": ("pos.cancel.create",),
                "actions": [],
            },
            {
                "key": "shift",
                "title": "Смена кассы",
                "description": "Открытие и закрытие кассовой смены.",
                "permission_codes": ("pos.cashdesk.open", "pos.cashdesk.close"),
                "actions": [],
            },
            {
                "key": "cash_history",
                "title": "История кассы",
                "description": "Просмотр истории операций кассы.",
                "permission_codes": ("pos.history.view",),
                "actions": [
                    {
                        "key": "all",
                        "title": "Полная история",
                        "permission_code": "pos.history.view_all",
                    }
                ],
            },
        ],
    },
    {
        "key": "warehouse",
        "title": "Warehouse",
        "capabilities": [
            {
                "key": "stock_view",
                "title": "Просмотр остатков",
                "description": "Просмотр складских остатков и движений.",
                "permission_codes": ("warehouse.view",),
                "actions": [],
            },
            {
                "key": "writeoff",
                "title": "Списание",
                "description": "Списание товаров со склада.",
                "permission_codes": ("warehouse.writeoff",),
                "actions": [],
            },
            {
                "key": "transfer",
                "title": "Перемещения",
                "description": "Перемещение товаров между магазинами.",
                "permission_codes": ("warehouse.transfer",),
                "actions": [],
            },
            {
                "key": "inventory",
                "title": "Инвентаризация",
                "description": "Проведение и принятие результатов инвентаризации.",
                "permission_codes": (
                    "inventory.session.start",
                    "inventory.session.submit",
                    "inventory.session.accept",
                ),
                "actions": [
                    {
                        "key": "reject",
                        "title": "Отклонение результатов",
                        "permission_code": "inventory.session.reject",
                    }
                ],
            },
        ],
    },
    {
        "key": "catalog",
        "title": "Catalog",
        "capabilities": [
            {
                "key": "create_products",
                "title": "Создание товаров",
                "description": "Создание товаров и вариантов.",
                "permission_codes": ("catalog.product.create", "catalog.variant.manage"),
                "actions": [],
            },
            {
                "key": "edit_products",
                "title": "Редактирование товаров",
                "description": "Редактирование карточек, вариантов и свойств.",
                "permission_codes": ("catalog.product.edit", "catalog.variant.manage"),
                "actions": [],
            },
            {
                "key": "print_labels",
                "title": "Печать ценников",
                "description": "Управление печатью и шаблонами ценников.",
                "permission_codes": ("catalog.price.manage",),
                "actions": [],
            },
            {
                "key": "media",
                "title": "Изображения",
                "description": "Управление изображениями товаров.",
                "permission_codes": ("catalog.image.manage",),
                "actions": [],
            },
            {
                "key": "purchase_price",
                "title": "Закупочные цены",
                "description": "Просмотр и изменение закупочных цен.",
                "permission_codes": ("catalog.purchase_price.view",),
                "actions": [
                    {
                        "key": "edit",
                        "title": "Изменять закупочную цену",
                        "permission_code": "catalog.purchase_price.edit",
                    }
                ],
            },
            {
                "key": "owner",
                "title": "Владелец товара",
                "description": "Просмотр и изменение владельца карточки товара.",
                "permission_codes": ("catalog.owner.view",),
                "actions": [
                    {
                        "key": "assign",
                        "title": "Изменять владельца",
                        "permission_code": "catalog.owner.assign",
                    }
                ],
            },
        ],
    },
    {
        "key": "purchasing",
        "title": "Purchasing",
        "capabilities": [
            {
                "key": "create_shipments",
                "title": "Создание поставок",
                "description": "Создание и редактирование поступлений.",
                "permission_codes": ("purchasing.shipment.create",),
                "actions": [],
            },
            {
                "key": "confirm_shipments",
                "title": "Подтверждение поставок",
                "description": "Подтверждение поступлений на склад.",
                "permission_codes": ("purchasing.shipment.confirm",),
                "actions": [],
            },
        ],
    },
    {
        "key": "reports",
        "title": "Reports",
        "capabilities": [
            {
                "key": "view_reports",
                "title": "Просмотр отчетов",
                "description": "Доступ к аналитическим отчетам.",
                "permission_codes": ("reports.view",),
                "actions": [
                    {"key": "export", "title": "Экспорт", "permission_code": "reports.export"},
                ],
            },
        ],
    },
    {
        "key": "notifications",
        "title": "Notifications",
        "capabilities": [
            {
                "key": "sales_all",
                "title": "Уведомления о продажах",
                "description": "Получать уведомления о продажах по всем товарам.",
                "permission_codes": ("notifications.receive_all_sales",),
                "actions": [],
            },
        ],
    },
    {
        "key": "administration",
        "title": "Administration",
        "capabilities": [
            {
                "key": "stores",
                "title": "Магазины",
                "description": "Управление магазинами и складом.",
                "permission_codes": ("stores.manage",),
                "actions": [],
            },
            {
                "key": "users",
                "title": "Пользователи и сотрудники",
                "description": "Управление сотрудниками и учетными записями.",
                "permission_codes": ("employees.manage", "users.manage"),
                "actions": [],
            },
            {
                "key": "roles",
                "title": "Роли и права",
                "description": "Управление ролями и назначениями.",
                "permission_codes": ("roles.manage",),
                "actions": [],
            },
            {
                "key": "admin_access",
                "title": "Админ-доступ",
                "description": "Расширенные административные возможности.",
                "permission_codes": ("admin.access",),
                "actions": [],
            },
        ],
    },
]


class OwnershipMode:
    ALL_PRODUCTS = "all_products"
    OWNED_ONLY = "owned_only"
    NO_OWNERSHIP_FILTER = "no_ownership_filter"

    CHOICES = (
        (ALL_PRODUCTS, "Все товары"),
        (OWNED_ONLY, "Только свои товары"),
        (NO_OWNERSHIP_FILTER, "Без фильтра владельца"),
    )


class ReportScope:
    STORE_ONLY = "store_only"
    ALL_STORES = "all_stores"

    CHOICES = (
        (STORE_ONLY, "Только текущий магазин"),
        (ALL_STORES, "Все магазины"),
    )


ROLE_PRESETS = {
    "Admin": {
        "is_system": True,
        "permissions": tuple(PERMISSIONS.keys()),
        "ownership_mode": OwnershipMode.NO_OWNERSHIP_FILTER,
        "can_assign_product_owner": True,
        "report_scope": ReportScope.ALL_STORES,
    },
    "Manager": {
        "is_system": True,
        "permissions": (
            "pos.cashdesk.open",
            "pos.cashdesk.close",
            "pos.sale.create",
            "pos.discount.apply",
            "pos.refund.create",
            "pos.refund.partial",
            "pos.cancel.create",
            "pos.history.view",
            "warehouse.view",
            "warehouse.writeoff",
            "warehouse.transfer",
            "inventory.session.start",
            "inventory.session.submit",
            "inventory.session.accept",
            "purchasing.shipment.create",
            "purchasing.shipment.confirm",
            "catalog.product.create",
            "catalog.product.edit",
            "catalog.variant.manage",
            "catalog.price.manage",
            "catalog.image.manage",
            "catalog.purchase_price.view",
            "catalog.owner.view",
            "catalog.owner.assign",
            "reports.view",
            "reports.export",
            "notifications.receive_all_sales",
            "admin.access",
        ),
        "ownership_mode": OwnershipMode.ALL_PRODUCTS,
        "can_assign_product_owner": True,
        "report_scope": ReportScope.STORE_ONLY,
    },
    "Cashier": {
        "is_system": True,
        "permissions": (
            "pos.cashdesk.open",
            "pos.cashdesk.close",
            "pos.sale.create",
            "pos.refund.partial",
            "pos.cancel.create",
            "pos.history.view",
        ),
        "ownership_mode": OwnershipMode.OWNED_ONLY,
        "can_assign_product_owner": False,
        "report_scope": ReportScope.STORE_ONLY,
    },
    "Warehouse Clerk": {
        "is_system": True,
        "permissions": (
            "warehouse.view",
            "warehouse.writeoff",
            "warehouse.transfer",
            "inventory.session.start",
            "inventory.session.submit",
            "inventory.session.accept",
            "inventory.session.reject",
            "purchasing.shipment.create",
            "catalog.price.manage",
            "catalog.purchase_price.view",
            "reports.view",
        ),
        "ownership_mode": OwnershipMode.OWNED_ONLY,
        "can_assign_product_owner": False,
        "report_scope": ReportScope.STORE_ONLY,
    },
}

# Backward compatibility for legacy seed logic.
ROLE_TEMPLATES = {name: tuple(meta["permissions"]) for name, meta in ROLE_PRESETS.items()}
