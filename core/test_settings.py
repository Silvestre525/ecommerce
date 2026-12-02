"""Isolated defaults: no dotenv, PostgreSQL, Redis, SMTP or real Celery broker."""

import os
from unittest.mock import patch

with patch.dict(os.environ, {
    "APP_ENV": "test",
    "SECRET_KEY": "django-insecure-isolated-test-key",
    "DEBUG": "false",
    "DJANGO_LOAD_DOTENV": "false",
    "LOG_TO_FILE": "false",
    "ALLOW_DEMO_DATA": "false",
    "AFIP_ENABLED": "false",
    "AFIP_PRODUCTION": "false",
    "AFIP_PRODUCTION_ENABLED": "false",
    "AFIPSDK_ACCESS_TOKEN": "",
    "AFIPSDK_CUIT": "",
    "AFIPSDK_POS": "",
    "AFIPSDK_TYPE": "",
}):
    from .settings import *  # noqa: F403

APP_ENV = "test"
DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_STORE_EAGER_RESULT = False
SECURE_SSL_REDIRECT = False
SECURE_PROXY_SSL_HEADER = None
SECURE_HSTS_SECONDS = 0
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
CORS_ALLOWED_ORIGINS = []
CSRF_TRUSTED_ORIGINS = []
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
