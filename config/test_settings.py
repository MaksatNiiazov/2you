from .settings import *  # noqa: F403

DATABASES = {
    alias: {**database_config, "CONN_MAX_AGE": 0}
    for alias, database_config in DATABASES.items()
}

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
TELEGRAM_BOT_TOKEN = ""
