import os
import tempfile
from pathlib import Path

from .settings import *  # noqa: F403

SECRET_KEY = "test"
DEBUG = True
# SQLite in memory, unless DATABASE_URL picks Postgres (CI): production is
# Postgres, and only it refuses things like FOR UPDATE on an outer join.
if os.environ.get("DATABASE_URL"):
    DATABASES = {"default": env.db("DATABASE_URL")}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
STATIC_ROOT = Path(tempfile.mkdtemp(prefix="vhub-static-"))
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
ALLOWED_HOSTS = ["testserver", "localhost"]
HUB_SOURCE = "fixture"
VTODO_API_TOKEN = ""
VJOURNAL_API_TOKEN = ""
VUPLOAD_URL = ""
VUPLOAD_APP_KEY = ""
PHOTO_LOCAL_DIR = Path(tempfile.mkdtemp(prefix="vhub-photos-"))
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
EMAIL_ENABLED = True
