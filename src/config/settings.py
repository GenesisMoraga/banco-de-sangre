"""Django settings. All environment-specific values come from environment variables."""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from config.paths import ORIGINAL_DATASET_DIR


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"Missing required environment variable {name}.")
    return value


def bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    if value.lower() in ("true", "1"):
        return True
    if value.lower() in ("false", "0"):
        return False
    raise ImproperlyConfigured(f"{name} must be 'true' or 'false', got {value!r}.")


def database_config() -> dict:
    """DATABASE_URL when given (e.g. Neon), otherwise the separate POSTGRES_* variables.

    Docker Compose passes the raw credentials as separate variables because it cannot
    percent-encode them into a URL. A DATABASE_URL must already be percent-encoded.
    """
    postgresql = "django.db.backends.postgresql"
    url = os.environ.get("DATABASE_URL")
    if not url:
        return {
            "ENGINE": postgresql,
            "NAME": required_env("POSTGRES_DB"),
            "USER": required_env("POSTGRES_USER"),
            "PASSWORD": required_env("POSTGRES_PASSWORD"),
            "HOST": required_env("POSTGRES_HOST"),
        }
    config = dj_database_url.parse(url)
    # PostgreSQL is a requirement: the inventory relies on its advisory locks and constraints.
    if config["ENGINE"] != postgresql:
        raise ImproperlyConfigured(f"DATABASE_URL must use PostgreSQL, got {config['ENGINE']!r}.")
    return config


SECRET_KEY = required_env("DJANGO_SECRET_KEY")
DEBUG = bool_env("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = [
    host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if host.strip()
]

INSTALLED_APPS = [
    "rest_framework",
    "blood_bank",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

# PostgreSQL only: there is deliberately no SQLite fallback.
DATABASES = {"default": database_config()}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The files bootstrap imports: the original challenge files unless DATASET_DIR names another
# directory with the same files and formats.
DATASET_DIR = Path(os.environ.get("DATASET_DIR") or ORIGINAL_DATASET_DIR)

LANGUAGE_CODE = "en-us"
USE_I18N = False
TIME_ZONE = "America/Santiago"
USE_TZ = True

# Authentication is out of scope for this challenge. JSON only: the browsable API would need
# templates and a user interface is out of scope too (Swagger UI brings its own renderer).
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}
