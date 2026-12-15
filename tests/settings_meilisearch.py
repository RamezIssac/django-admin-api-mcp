"""tests.settings plus django-meili and tests.meiliapp (nox -s tests_meilisearch). MEILI_URL and MEILI_API_KEY
name the Meilisearch server of the engine and source tests."""

import os
from urllib.parse import urlsplit

from tests.settings import *

MEILI_OPTIONS = {
    "URL": os.environ.get("MEILI_URL", "http://127.0.0.1:7700"),
    "API_KEY": os.environ.get("MEILI_API_KEY"),
}
INSTALLED_APPS = [*INSTALLED_APPS, "django_meili", "tests.meiliapp"]
_server = urlsplit(MEILI_OPTIONS["URL"])
MEILISEARCH = {
    "HTTPS": _server.scheme == "https",
    "HOST": _server.hostname,
    "PORT": _server.port,
    "MASTER_KEY": MEILI_OPTIONS["API_KEY"],
}
