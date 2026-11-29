"""Settings for the smoke test: django-erp-framework's `api_tests` app served by admin_api_mcp."""

SECRET_KEY = "smoke"
DEBUG = True
USE_TZ = True
SITE_ID = 1
ROOT_URLCONF = "api_tests.urls"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sites",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "jazzy_tabler",
    "crequest",
    "crispy_forms",
    "crispy_bootstrap4",
    "reversion",
    "tabular_permissions",
    "slick_reporting",
    "erp_framework",
    "erp_framework.admin",
    "erp_framework.activity",
    "erp_framework.reporting",
    "erp_framework.docs",
    "django.contrib.admin",
    "admin_api_mcp",
    "api_tests",
]
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "crequest.middleware.CrequestMiddleware",
    "admin_api_mcp.middleware.ApiRequestMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.static",
            ]
        },
    }
]
MIGRATION_MODULES = {"sessions": None, "reversion": None}
CRISPY_TEMPLATE_PACK = "bootstrap4"
STATIC_URL = "/static/"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # test-only hasher
