import os
from datetime import timedelta
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, True),
    ALLOWED_HOSTS=(list, ["*"]),
    DATABASE_URL=(str, ""),
    REDIS_URL=(str, "redis://localhost:6379/0"),
    SECRET_KEY=(str, "dev-secret-key-change-in-production-please-32chars"),
    ENCRYPTION_KEY=(str, ""),
    JWT_ACCESS_MINUTES=(int, 30),
    JWT_REFRESH_DAYS=(int, 7),
)
environ.Env.read_env(os.path.join(BASE_DIR, ".env"))

SECRET_KEY = env("SECRET_KEY")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")

if not DEBUG:
    # Production safety checks.
    if SECRET_KEY.startswith("dev-") or len(SECRET_KEY) < 32:
        raise ImproperlyConfigured("SECRET_KEY must be a strong unique value in production.")
    if not env("ENCRYPTION_KEY"):
        raise ImproperlyConfigured("ENCRYPTION_KEY is required in production (32-byte hex/base64).")
    if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
        raise ImproperlyConfigured("ALLOWED_HOSTS must list explicit hostnames in production (no '*').")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "channels",
    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "django_filters",
    "apps.accounts",
    "apps.ai_providers",
    "apps.projects",
    "apps.chat",
    "apps.subscriptions",
    "apps.payments",
    "apps.notifications",
    "apps.audit",
    "apps.system",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# Database: PostgreSQL in production (DATABASE_URL), SQLite in development.
DATABASE_URL = env("DATABASE_URL")
if DATABASE_URL:
    import dj_database_url

    DATABASES = {"default": dj_database_url.parse(DATABASE_URL, conn_max_age=600)}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

# Redis / Channels
REDIS_URL = env("REDIS_URL")
_redis_available = False
try:
    import redis as _r

    _r.from_url(REDIS_URL).ping()
    _redis_available = True
except Exception:
    _redis_available = False

if _redis_available:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [REDIS_URL]},
        }
    }
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
        }
    }
else:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Celery
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TASK_ALWAYS_EAGER = not _redis_available
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BEAT_SCHEDULE = {
    "expire-subscriptions": {
        "task": "apps.subscriptions.tasks.expire_subscriptions",
        "schedule": 300.0,
    },
    "recover-stale-projects": {
        "task": "apps.projects.tasks.recover_stale_tasks",
        "schedule": 120.0,
    },
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = env("MEDIA_ROOT", default=str(BASE_DIR / "media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.accounts.authentication.ActiveUserJWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "config.pagination.StandardPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_RATES": {
        "auth": env("AUTH_THROTTLE_RATE", default="30/min"),
        "api_explorer": env("API_EXPLORER_THROTTLE_RATE", default="120/min"),
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env("JWT_ACCESS_MINUTES")),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env("JWT_REFRESH_DAYS")),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# CORS: production only allowed origins from env.
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_ALLOW_ALL_ORIGINS = DEBUG and not CORS_ALLOWED_ORIGINS
CORS_ALLOW_CREDENTIALS = True

CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=CORS_ALLOWED_ORIGINS)

SPECTACULAR_SETTINGS = {
    "TITLE": "Multi-AI Project Builder API",
    "DESCRIPTION": (
        "Backend API for the Multi-AI Project Builder SaaS platform.\n\n"
        "## Authentication\n"
        "1. Call `POST /api/accounts/login/` (or `POST /api/auth/token/`) with `email` and `password`.\n"
        "2. Copy the `access` token.\n"
        "3. Click **Authorize**, paste the token and confirm. Every request then sends "
        "`Authorization: Bearer <access>`.\n"
        "4. Refresh with `POST /api/auth/token/refresh/` using the `refresh` token. Refresh tokens rotate and old ones are blacklisted.\n\n"
        "## Permissions\n"
        "Admin endpoints check role permissions on the server for every request. "
        "Permission codes are listed in each operation description. Super Admin has every permission.\n\n"
        "## Errors\n"
        "Errors use standard DRF shapes: `{\"detail\": \"message\"}` or field errors like "
        "`{\"email\": [\"This field is required.\"]}` with status 400. "
        "401 means missing/expired token, 403 means missing permission, 404 means not found.\n\n"
        "## WebSocket\n"
        "Project updates use `ws://<host>/ws/projects/{project_id}/?token=<access_token>`. "
        "The token is the JWT access token. Only the project owner or staff with project view permission can connect. "
        "Every server message is JSON with `event`, `project_id`, `event_id` and event-specific fields. "
        "Events: `connected`, `planning_started`, `planning_completed`, `task_started`, `task_retry`, "
        "`task_completed`, `task_failed`, `fix_round_started`, `project_paused`, `project_resumed`, "
        "`project_cancelled`, `project_completed`, `project_failed`. "
        "Clients can send `{\"type\": \"recovery\", \"last_event_id\": \"...\"}` to replay missed events. "
        "`GET /api/system/api-explorer/` also lists every WebSocket endpoint and payload.\n\n"
        "## Receipts\n"
        "Payment receipts are private. Use `GET /api/payments/{id}/receipt/` with the owner or payment reviewer token."
    ),
    "VERSION": "3.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # Swagger UI and ReDoc assets are served locally from /static/vendor/ so the
    # docs work offline and on networks where public CDNs are blocked.
    "SWAGGER_UI_DIST": "/static/vendor/swagger-ui",
    "SWAGGER_UI_FAVICON_HREF": "/static/vendor/swagger-ui/favicon-32x32.png",
    "REDOC_DIST": "/static/vendor/redoc",
    "COMPONENT_SPLIT_REQUEST": True,
    "SORT_OPERATIONS": False,
    "TAGS": [
        {"name": "Authentication", "description": "Register, login, refresh, logout, email verification and password reset."},
        {"name": "Users", "description": "User profile and admin user management."},
        {"name": "Roles & Permissions", "description": "RBAC roles and permission codes."},
        {"name": "AI Providers", "description": "AI provider adapter configuration."},
        {"name": "AI Models", "description": "AI models available under providers."},
        {"name": "API Keys", "description": "Encrypted user AI API keys and model selection."},
        {"name": "Projects", "description": "Project creation, execution control and inspection."},
        {"name": "Tasks", "description": "Task monitor and retries."},
        {"name": "Chat", "description": "Conversations, messages and streaming."},
        {"name": "Plans", "description": "Subscription plans."},
        {"name": "Subscriptions", "description": "User subscriptions and admin subscription operations."},
        {"name": "Payments", "description": "Manual payment requests, approval and private receipts."},
        {"name": "Notifications", "description": "User notifications and admin broadcasts."},
        {"name": "Audit Logs", "description": "Read-only audit trail."},
        {"name": "System Settings", "description": "Runtime settings, public config and platform stats."},
        {"name": "Health", "description": "Service health check."},
        {"name": "API Explorer", "description": "Endpoint inventory and in-app tester."},
    ],
    "ENUM_NAME_OVERRIDES": {
        "RoleNameEnum": "apps.accounts.models.Role.ROLE_CHOICES",
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "apps.api_docs.add_error_responses",
    ],
}

# Encryption key for user AI API keys.
ENCRYPTION_KEY = env("ENCRYPTION_KEY")
if not ENCRYPTION_KEY:
    import hashlib

    ENCRYPTION_KEY = hashlib.sha256(SECRET_KEY.encode()).hexdigest()

FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3002")
GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", default="")
# Never expose email/reset tokens in production responses.
EXPOSE_AUTH_TOKENS = DEBUG and env.bool("EXPOSE_AUTH_TOKENS", default=True)

# Email
EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend" if DEBUG else "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@multiaibuilder.local")

# Upload limits
MAX_RECEIPT_SIZE = env.int("MAX_RECEIPT_SIZE", default=5 * 1024 * 1024)  # 5 MB

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "[{levelname}] {name}: {message}", "style": "{"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "simple"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}
