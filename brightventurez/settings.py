import os
from pathlib import Path
from urllib.parse import urlparse

import dj_database_url
from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# ===============================
# ENVIRONMENT (.env)
# All secrets live in the .env file at the project root (never committed).
# Real environment variables (Railway / Render dashboard) take priority over .env.
# ===============================
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


DEBUG = env_bool("DEBUG", False)

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY is not set. Add it to your .env file (see .env.example)."
    )

# ===============================
# WEBSITE URL
# ===============================
SITE_URL = os.getenv("SITE_URL", "https://brightventurez.com.ng").rstrip("/")
_SITE_HOST = urlparse(SITE_URL).hostname or "brightventurez.com.ng"

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

ALLOWED_HOSTS = env_list(
    "ALLOWED_HOSTS",
    f"{_SITE_HOST},www.{_SITE_HOST},localhost,127.0.0.1",
)

# Django 4+ requires trusted origins (scheme included) for HTTPS form posts.
CSRF_TRUSTED_ORIGINS = env_list(
    "CSRF_TRUSTED_ORIGINS",
    f"{SITE_URL},https://www.{_SITE_HOST}",
)


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
    "core.apps.CoreConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "brightventurez.urls"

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
                "core.context_processors.global_context",
            ],
        },
    },
]

WSGI_APPLICATION = "brightventurez.wsgi.application"

# ===============================
# DATABASE
# Local SQLite for now. To move to PostgreSQL later, only change DATABASE_URL in .env, e.g.
#   DATABASE_URL=postgresql://USER:PASSWORD@HOST:PORT/NAME?sslmode=require
# ===============================
DATABASES = {
    "default": dj_database_url.parse(
        os.getenv("DATABASE_URL", "sqlite:///db.sqlite3"),
        conn_max_age=600,
        conn_health_checks=True,
    )
}
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    # Anchor a relative sqlite path to the project folder so it never depends on the cwd.
    DATABASES["default"].pop("CONN_MAX_AGE", None)
    DATABASES["default"].pop("CONN_HEALTH_CHECKS", None)
    _db_name = str(DATABASES["default"]["NAME"])
    if _db_name != ":memory:" and not os.path.isabs(_db_name):
        DATABASES["default"]["NAME"] = BASE_DIR / _db_name


# Password rules (previously disabled - weak passwords were accepted).
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

# Static files (CSS, JS, images)
STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
STATICFILES_DIRS = [BASE_DIR / "static"]  # Only if you have a /static folder with extra files

# WhiteNoise static files storage.
# NOTE: the old STATICFILES_STORAGE setting was removed in Django 5.1+, so it was being ignored.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "brightventurez.storage.ForgivingManifestStaticFilesStorage"},
}

# Media files (user uploads)
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Login settings
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/dashboard/"

# ===============================
# SECURITY (production hardening - active whenever DEBUG is False)
# ===============================
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

if not DEBUG:
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "2592000"))  # 30 days

# ===============================
# API KEYS (all read from .env)
# ===============================
# Paystack
PAYSTACK_SECRET_KEY = os.getenv("PAYSTACK_SECRET_KEY", "")
PAYSTACK_BASE_URL = os.getenv("PAYSTACK_BASE_URL", "https://api.paystack.co")
PAYSTACK_CALLBACK_URL = os.getenv("PAYSTACK_CALLBACK_URL", f"{SITE_URL}/payment/verify/")
# Paste this URL into the Paystack dashboard (Settings > API Keys & Webhooks > Live Webhook URL).
PAYSTACK_WEBHOOK_URL = os.getenv("PAYSTACK_WEBHOOK_URL", f"{SITE_URL}/paystack/webhook/")
PROVIDER_SUBACCOUNT = os.getenv("PROVIDER_SUBACCOUNT", "")
MIN_FUNDING_AMOUNT = int(os.getenv("MIN_FUNDING_AMOUNT", "100"))
MAX_FUNDING_AMOUNT = int(os.getenv("MAX_FUNDING_AMOUNT", "1000000"))


# VTU API configuration
VTU_API_KEY = os.getenv("VTU_API_KEY", "")
VTU_BASE_URL = os.getenv("VTU_BASE_URL", "https://api.epins.com.ng/v3/autho")
PROCESSING_FEE = 15
PLATFORM_MIN_PROFIT = 150
MIN_PLATFORM_PCT = 2
MAX_PLATFORM_PCT = 30
EXTERNAL_TIMEOUT = 20

DATA_PAYOUT = {
    "500MB": 80.00,
    "1GB": 240.00,
    "2GB": 450.00,
}

Q_CLUSTER = {
    "name": "brightventurez",
    "workers": 2,
    "timeout": 90,
    "retry": 120,
    "queue_limit": 50,
    "bulk": 10,
    "orm": "default",  # Use Django ORM
}
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'unique-brightventurez-cache',
    }
}

EMAIL_HOST = os.getenv('EMAIL_HOST', 'smtp.gmail.com')  # Or your email provider
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.getenv('EMAIL_USER', '')  # Your email
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_PASS', '')  # App password if Gmail
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER or f"no-reply@{_SITE_HOST}"
# Without email credentials, emails (e.g. password reset) print to the console instead of crashing.
if EMAIL_HOST_USER and EMAIL_HOST_PASSWORD:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "DEBUG" if DEBUG else "INFO",
    },
}
