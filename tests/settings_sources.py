"""The read-only source adapter tests (nox session ``tests_sources``): the libraries, their settings and
``tests.sourcesapp``."""

from tests.settings import *

INSTALLED_APPS = [*INSTALLED_APPS, "modelsearch", "tests.sourcesapp"]
TASKS = {"default": {"BACKEND": "django_tasks.backends.immediate.ImmediateBackend"}}  # modelsearch's index writes
