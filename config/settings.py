from pathlib import Path

import environ

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    CSRF_TRUSTED_ORIGINS=(list, []),
)

BASE_DIR = Path(__file__).resolve().parent.parent
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY", default="django-insecure-change-me-in-production")
DEBUG = env("DEBUG")
# Production sets REQUIRE_SECRET_KEY (config/deploy.yml). The image build
# runs collectstatic without one.
if env.bool("REQUIRE_SECRET_KEY", default=False) and (not SECRET_KEY or SECRET_KEY.startswith("django-insecure")):
    raise RuntimeError("SECRET_KEY must be set")

ALLOWED_HOSTS = env("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")

# kamal-proxy terminates TLS and sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_NAME = "__Host-sessionid"
CSRF_COOKIE_NAME = "__Host-csrftoken"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# The hub stays signed in on the kitchen screen for months.
SESSION_COOKIE_AGE = 60 * 60 * 24 * 365
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=60 * 60 * 24 * 365)
else:
    # __Host- cookies need Secure, which plain http://localhost can't set.
    SESSION_COOKIE_NAME = "sessionid"
    CSRF_COOKIE_NAME = "csrftoken"

INSTALLED_APPS = [
    "apps.users.apps.UsersConfig",
    "apps.accounts.apps.AccountsConfig",
    "apps.households.apps.HouseholdsConfig",
    "apps.hub.apps.HubConfig",
    "apps.photos.apps.PhotosConfig",
    "apps.devices.apps.DevicesConfig",
    "apps.calendars.apps.CalendarsConfig",
    "apps.boards.apps.BoardsConfig",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "whitenoise.runserver_nostatic",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "observability.UserMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    # Last: it calls sync views itself, to label their profile samples
    # (observability/profiling.py).
    "observability.profiling.ProfileMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# uvicorn --reload doesn't clear Django's cached template loader the way
# runserver does, so development reads templates fresh each time.
if DEBUG:
    TEMPLATES[0]["APP_DIRS"] = False
    TEMPLATES[0]["OPTIONS"]["loaders"] = [
        "django.template.loaders.filesystem.Loader",
        "django.template.loaders.app_directories.Loader",
    ]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}
# DATABASE_PORT moves the connection to another port of the same server: 25061
# is DigitalOcean's PgBouncer pool (transaction mode), as for vTodo and
# vJournal. No prepared statements and no server-side cursors there.
if env("DATABASE_PORT", default=""):
    DATABASES["default"]["PORT"] = env.int("DATABASE_PORT")
    DATABASES["default"].setdefault("OPTIONS", {})["prepare_threshold"] = None
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
# Connections are reused rather than opened per request (each one is a TCP
# and TLS handshake plus a password exchange), and a health check reopens one
# the server has dropped instead of failing the request.
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
# Under ASGI a persistent connection (CONN_MAX_AGE) would be left open on a
# thread that's gone, so the web process keeps a small pool instead, as vTodo
# does. Small on purpose: the shared cluster is short on connection slots, and
# vHub needs few. It's one uvicorn worker (Dockerfile); sync views (including
# photo uploads) share one thread, and /hub/events checks run in the worker
# thread pool (one at a time per household, cached). So 1 kept open, at most
# 5—all PgBouncer clients in transaction mode in production, where idle ones
# don't hold Postgres backend slots. DB_POOL=False turns it off (start.sh
# sets it for migrate).
if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql" and env.bool("DB_POOL", default=True):
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DB_POOL_MIN", default=1),
        "max_size": env.int("DB_POOL_MAX", default=5),
        "timeout": env.int("DB_POOL_TIMEOUT", default=10),
        "max_idle": env.int("DB_POOL_MAX_IDLE", default=300),
    }

AUTH_USER_MODEL = "users.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"

# Pocket ID is the only sign-in. People are matched on its `sub`.
POCKET_ID_URL = env("POCKET_ID_URL", default="")
POCKET_ID_CLIENT_ID = env("POCKET_ID_CLIENT_ID", default="")
POCKET_ID_CLIENT_SECRET = env("POCKET_ID_CLIENT_SECRET", default="")
POCKET_ID_PROVIDER_ID = "pocketid"
SOCIALACCOUNT_ONLY = True
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_ADAPTER = "apps.accounts.adapters.SocialAccountAdapter"
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_UNIQUE_EMAIL = False
ACCOUNT_LOGOUT_ON_GET = False
SOCIALACCOUNT_PROVIDERS = {
    "openid_connect": {
        "OAUTH_PKCE_ENABLED": True,
        "SCOPE": ["openid", "profile", "email"],
        "APPS": [
            {
                "provider_id": POCKET_ID_PROVIDER_ID,
                "name": "Pocket ID",
                "client_id": POCKET_ID_CLIENT_ID,
                "secret": POCKET_ID_CLIENT_SECRET,
                "settings": {"server_url": POCKET_ID_URL.rstrip("/"), "oauth_pkce_enabled": True},
            }
        ]
        if POCKET_ID_URL and POCKET_ID_CLIENT_ID and POCKET_ID_CLIENT_SECRET
        else [],
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# Development serves static files straight from static/ (no collectstatic).
WHITENOISE_USE_FINDERS = DEBUG
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Where chores and lists come from (apps/sources). Chores: "fixture" reads
# apps/sources/fixtures/cpu.json and only logs writes; "live" talks to vTodo
# with VTODO_API_TOKEN. Lists come from vJournal when VJOURNAL_API_TOKEN (a
# vJournal agent's token) is set, else from the fixture.
HUB_SOURCE = env("HUB_SOURCE", default="fixture")
VTODO_API_URL = env("VTODO_API_URL", default="https://vtodo.crowdersoup.com").rstrip("/")
VTODO_API_TOKEN = env("VTODO_API_TOKEN", default="")
VJOURNAL_API_URL = env("VJOURNAL_API_URL", default="https://vjournal.crowdersoup.com").rstrip("/")
VJOURNAL_API_TOKEN = env("VJOURNAL_API_TOKEN", default="")
# A tap on a chore waits this long for Undo before it reaches vTodo.
CHORE_UNDO_SECONDS = env.int("CHORE_UNDO_SECONDS", default=10)

# Slideshow photos live in vUpload (internal, http://vupload:8080). Without a
# URL and key they are kept on local disk instead (development, tests).
VUPLOAD_URL = env("VUPLOAD_URL", default="")
VUPLOAD_APP_KEY = env("VUPLOAD_APP_KEY", default="")
PHOTO_LOCAL_DIR = Path(env("PHOTO_LOCAL_DIR", default=str(BASE_DIR / "var" / "photos")))
# What vHub accepts from a phone, before it makes the display copy.
PHOTO_MAX_UPLOAD_BYTES = env.int("PHOTO_MAX_UPLOAD_BYTES", default=30 * 1024 * 1024)
PHOTO_MAX_EDGE = env.int("PHOTO_MAX_EDGE", default=1920)
# Big phone uploads go to a temp file, not memory.
FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 40

# Invites go out by email (apps/households/invites.py). Production uses
# Resend's SMTP (config/deploy.yml); without EMAIL_HOST_PASSWORD nothing is
# sent and the Household page shows the invite link to copy instead.
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=465)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="vHub <noreply@localhost>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
EMAIL_ENABLED = env.bool(
    "EMAIL_ENABLED", default=not EMAIL_BACKEND.endswith("smtp.EmailBackend") or bool(EMAIL_HOST_PASSWORD)
)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"trace_id": {"()": "observability.TraceIdFilter"}},
    "formatters": {"plain": {"format": "%(levelname)s %(asctime)s %(name)s trace=%(trace_id)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["trace_id"], "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {"apps": {"level": "INFO"}},
}

# Errors, request tracing and logs to GlitchTip, profiles to Pyroscope
# (observability/). Each is off without its setting (SENTRY_DSN,
# PYROSCOPE_PASSWORD).
import observability  # noqa: E402

observability.init("web")
