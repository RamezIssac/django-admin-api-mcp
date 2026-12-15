"""tests.settings plus each search source library that is installed (nox -s tests_<source>, the Mutation and qa
workflows). MEILI_URL and MEILI_API_KEY name the Meilisearch server of the engine and source tests."""

import os
from urllib.parse import urlsplit

from tests.settings import *

if os.environ.get("MEILI_URL"):
    MEILI_OPTIONS = {"URL": os.environ["MEILI_URL"], "API_KEY": os.environ.get("MEILI_API_KEY")}
    INSTALLED_APPS = [*INSTALLED_APPS, "django_meili", "tests.meiliapp"]
    _server = urlsplit(MEILI_OPTIONS["URL"])
    MEILISEARCH = {
        "HTTPS": _server.scheme == "https",
        "HOST": _server.hostname,
        "PORT": _server.port,
        "MASTER_KEY": MEILI_OPTIONS["API_KEY"],
    }
