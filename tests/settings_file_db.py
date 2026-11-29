"""tests.settings on the SQLite file named by ADMIN_API_TEST_DB (see test_migrate_from_admin_api.py)."""

import os

from tests.settings import *

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": os.environ["ADMIN_API_TEST_DB"]}}
