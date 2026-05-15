import os
from pathlib import Path
from django.urls import reverse_lazy

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env for local development if present.
env_path = BASE_DIR / ".env"
if env_path.exists():
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if not line or line.strip().startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "insecure-dev-key")

DEBUG = os.getenv("DJANGO_DEBUG", "0") == "1"

ALLOWED_HOSTS = [
    host.strip() for host in os.getenv("DJANGO_ALLOWED_HOSTS", "*").split(",") if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip() for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()
]

INSTALLED_APPS = [
    "unfold",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "accounts",
    "catalog",
    "audit",
    "inventory",
    "purchasing",
    "pos",
    "notifications",
    "reports",
    "warehouse",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.ActiveStoreMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.navigation",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# DATABASES = {
#     "default": {
#         "ENGINE": "django.db.backends.postgresql",
#         "NAME": os.getenv("DB_NAME", "retail"),
#         "USER": os.getenv("DB_USER", "retail"),
#         "PASSWORD": os.getenv("DB_PASSWORD", "retail"),
#         "HOST": os.getenv("DB_HOST", "db"),
#         "PORT": os.getenv("DB_PORT", "5432"),
#     }
# }

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ru"
TIME_ZONE = "Asia/Bishkek"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

DEFAULT_CURRENCY_CODE = os.getenv("DEFAULT_CURRENCY_CODE", "KGS")
LOW_STOCK_THRESHOLD = int(os.getenv("LOW_STOCK_THRESHOLD", "3"))
DASHBOARD_LOW_STOCK_LIMIT = int(os.getenv("DASHBOARD_LOW_STOCK_LIMIT", "5"))

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
DEFAULT_TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"

UNFOLD = {
    "SITE_TITLE": "Retail Management",
    "SITE_HEADER": "Retail Management",
    "SITE_SYMBOL": "storefront",
    "DASHBOARD_CALLBACK": "core.admin_dashboard.dashboard_callback",
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": True,
        "navigation": [
            {
                "title": "Обзор",
                "items": [
                    {"title": "Главная", "icon": "dashboard", "link": reverse_lazy("admin:index")},
                ],
            },
            {
                "title": "База",
                "items": [
                    {"title": "Бизнесы", "icon": "corporate_fare", "link": reverse_lazy("admin:core_business_changelist")},
                    {"title": "Магазины", "icon": "store", "link": reverse_lazy("admin:core_store_changelist")},
                    {"title": "Склады", "icon": "warehouse", "link": reverse_lazy("admin:core_warehouse_changelist")},
                ],
            },
            {
                "title": "Каталог",
                "items": [
                    {"title": "Товары", "icon": "inventory_2", "link": reverse_lazy("admin:catalog_product_changelist")},
                    {"title": "Варианты", "icon": "qr_code", "link": reverse_lazy("admin:catalog_productvariant_changelist")},
                    {"title": "Цвета", "icon": "palette", "link": reverse_lazy("admin:catalog_color_changelist")},
                    {"title": "Размеры", "icon": "straighten", "link": reverse_lazy("admin:catalog_size_changelist")},
                    {"title": "Изображения товаров", "icon": "image", "link": reverse_lazy("admin:catalog_productimage_changelist")},
                    {"title": "Наборы по цвету", "icon": "collections", "link": reverse_lazy("admin:catalog_productcolorimageset_changelist")},
                    {"title": "Изображения цветов", "icon": "photo_library", "link": reverse_lazy("admin:catalog_productcolorimage_changelist")},
                    {"title": "История цен", "icon": "history", "link": reverse_lazy("admin:catalog_pricehistory_changelist")},
                    {"title": "Счетчики штрихкодов", "icon": "qr_code_scanner", "link": reverse_lazy("admin:catalog_barcodesequence_changelist")},
                ],
            },
            {
                "title": "Продажи",
                "items": [
                    {"title": "Смены кассы", "icon": "point_of_sale", "link": reverse_lazy("admin:pos_cashdesksession_changelist")},
                    {"title": "Чеки", "icon": "receipt_long", "link": reverse_lazy("admin:pos_salereceipt_changelist")},
                    {"title": "Позиции чеков", "icon": "playlist_add_check", "link": reverse_lazy("admin:pos_saleitem_changelist")},
                    {"title": "Оплаты", "icon": "payments", "link": reverse_lazy("admin:pos_salepayment_changelist")},
                    {"title": "Возвраты", "icon": "assignment_return", "link": reverse_lazy("admin:pos_refund_changelist")},
                    {"title": "Позиции возвратов", "icon": "assignment_returned", "link": reverse_lazy("admin:pos_refunditem_changelist")},
                    {"title": "Оплаты возвратов", "icon": "currency_exchange", "link": reverse_lazy("admin:pos_refundpayment_changelist")},
                    {"title": "Отмены чеков", "icon": "block", "link": reverse_lazy("admin:pos_receiptcancellation_changelist")},
                ],
            },
            {
                "title": "Инвентаризация",
                "items": [
                    {"title": "Сессии", "icon": "inventory", "link": reverse_lazy("admin:inventory_inventorysession_changelist")},
                    {"title": "Позиции", "icon": "fact_check", "link": reverse_lazy("admin:inventory_inventorysessionitem_changelist")},
                    {"title": "Движения товара", "icon": "swap_vert", "link": reverse_lazy("admin:audit_stockmovement_changelist")},
                ],
            },
            {
                "title": "Склад",
                "items": [
                    {"title": "Списания", "icon": "delete_forever", "link": reverse_lazy("admin:warehouse_writeoff_changelist")},
                    {"title": "Перемещения", "icon": "swap_horiz", "link": reverse_lazy("admin:warehouse_transfer_changelist")},
                ],
            },
            {
                "title": "Поступления",
                "items": [
                    {"title": "Поставки", "icon": "local_shipping", "link": reverse_lazy("admin:purchasing_incomingshipment_changelist")},
                    {"title": "Строки поставок", "icon": "format_list_bulleted", "link": reverse_lazy("admin:purchasing_incomingshipmentline_changelist")},
                    {"title": "Поставщики", "icon": "groups", "link": reverse_lazy("admin:purchasing_supplier_changelist")},
                ],
            },
            {
                "title": "Пользователи и доступы",
                "items": [
                    {"title": "Роли", "icon": "badge", "link": reverse_lazy("admin:accounts_role_changelist")},
                    {"title": "Права ролей", "icon": "rule", "link": reverse_lazy("admin:accounts_rolepermission_changelist")},
                    {"title": "Роли пользователей", "icon": "supervisor_account", "link": reverse_lazy("admin:accounts_userrole_changelist")},
                    {"title": "Сотрудники", "icon": "person", "link": reverse_lazy("admin:accounts_employeeprofile_changelist")},
                    {"title": "Разрешения", "icon": "lock", "link": reverse_lazy("admin:accounts_permission_changelist")},
                ],
            },
            {
                "title": "Аудит и уведомления",
                "items": [
                    {"title": "Журнал аудита", "icon": "policy", "link": reverse_lazy("admin:audit_auditlog_changelist")},
                    {"title": "Очередь Telegram", "icon": "send", "link": reverse_lazy("admin:notifications_telegramoutbox_changelist")},
                ],
            },
        ],
    },
}
