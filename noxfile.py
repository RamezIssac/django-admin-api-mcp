"""Test matrix and lint, run with nox (https://nox.thea.codes).

    uvx nox                                  # everything: lint + the whole matrix
    uvx nox -s lint
    uvx nox -s tests                         # the whole matrix
    uvx nox -s "tests(django=6.1, mcp=latest)"   # one combination (see `uvx nox -l`)
    uvx nox -s tests -- -k subadmin          # extra args go to pytest
    uvx nox -s tests_postgres                # search contrib on Postgres (POSTGRES_* env vars)
    uvx nox -s tests_haystack                # search sources and the Meilisearch engine, one session each
    uvx nox -s tests_modelsearch             # (tests/settings_sources.py; MEILI_URL for Meilisearch,
    uvx nox -s tests_dsl                     # ELASTICSEARCH_URL / OPENSEARCH_URL for the DSL server runs)
    uvx nox -s tests_meilisearch

Each combination gets its own venv (built by uv), with the dev dependencies of pyproject.toml
and the Django / MCP SDK / django-subadmin versions of that row. ``uv run pytest`` keeps using
the lock file (one combination); this is for the supported range.
"""

from __future__ import annotations

from pathlib import Path

import nox

nox.needs_version = ">=2025.2.9"
nox.options.default_venv_backend = "uv"
nox.options.reuse_venv = "yes"
nox.options.sessions = ["lint", "tests"]

PYPROJECT = nox.project.load_toml("pyproject.toml")

# Django version → Python: the lowest that version supports, within admin_api_mcp's range, so old
# Pythons are covered too. Each row runs with the lowest and the latest MCP SDK.
DJANGOS = {"4.2": "3.10", "5.2": "3.12", "6.1": "3.13"}
# django-subadmin follows Django's version and has no 4.2 or 6.0 release (tests/test_subadmin.py skips there).
SUBADMINS = {"5.2": "django-subadmin>=5.2,<6", "6.1": "django-subadmin>=6.1,<6.2"}
# MCP SDK: the lowest allowed and the latest allowed.
MCPS = {"2.3.0": "mcp==2.3.0", "latest": "mcp>=2.3,<3"}

MATRIX = [
    nox.param(python, django, mcp, id=f"django={django}, mcp={mcp}")
    for django, python in DJANGOS.items()
    for mcp in MCPS
] + [
    # One row each for the Python and Django versions between and above the rows above.
    nox.param(python, django, "latest", id=f"django={django}, mcp=latest, python={python}")
    for python, django in (("3.11", "5.2"), ("3.12", "6.0"), ("3.14", "6.1"))
]


def _dev_dependencies() -> list[str]:
    """The dev group minus the packages pinned per row."""
    pinned = ("django-subadmin", "mcp")
    return [dep for dep in nox.project.dependency_groups(PYPROJECT, "dev") if not dep.lower().startswith(pinned)]


@nox.session
@nox.parametrize("python, django, mcp", MATRIX)
def tests(session: nox.Session, django: str, mcp: str) -> None:
    """The test suite on one Django x MCP SDK combination."""
    major, minor = django.split(".")
    deps = ["-e", ".", *_dev_dependencies(), f"django>={django},<{major}.{int(minor) + 1}", MCPS[mcp]]
    subadmin = SUBADMINS.get(django)
    if subadmin:
        deps.append(subadmin)
    session.install(*deps)
    if not subadmin:
        # a reused venv may still have it from an older run
        session.run("uv", "pip", "uninstall", "--python", session.python, "django-subadmin", silent=True)
    session.run("pytest", "-q", "-rs", *session.posargs)


# The search contrib's Postgres paths (pg_trgm, GIN index, trigram pass) and the resolver on top.
POSTGRES_TESTS = [*sorted(str(p) for p in Path("tests").glob("test_search_*.py")), "tests/test_mcp_resolve.py"]


@nox.session(python="3.12")
def tests_postgres(session: nox.Session) -> None:
    """The search contrib tests on Postgres; the server comes from POSTGRES_HOST / _PORT / _USER /
    _PASSWORD / _DB (see tests/settings_postgres.py)."""
    session.install("-e", ".", *_dev_dependencies(), "django>=5.2,<5.3", MCPS["latest"], "psycopg[binary]")
    session.run("pytest", "-q", "-rs", "--ds", "tests.settings_postgres", *(session.posargs or POSTGRES_TESTS))


# The search sources and the Meilisearch engine, each with its dependency group (tests/settings_sources.py).
def run_source_tests(session: nox.Session, group: str, django: str, tests: list, package: str = ".") -> None:
    """Install ``package`` with the libraries of ``group`` and ``django``, run ``tests`` (or the posargs)."""
    libraries = nox.project.dependency_groups(PYPROJECT, group)
    session.install("-e", package, *_dev_dependencies(), django, MCPS["latest"], *libraries)
    session.run("pytest", "-q", "-rs", "--ds", "tests.settings_sources", *(session.posargs or tests))


@nox.session(python="3.13")
def tests_haystack(session: nox.Session) -> None:
    """The Haystack source on Whoosh in RAM."""
    run_source_tests(session, "haystack-tests", "django>=6.1,<6.2", ["tests/test_search_sources_haystack.py"])


@nox.session(python="3.12")
def tests_modelsearch(session: nox.Session) -> None:
    """The modelsearch source on SQLite FTS5, its index written by the django-tasks immediate backend."""
    run_source_tests(session, "modelsearch-tests", "django>=5.2,<5.3", ["tests/test_search_sources_modelsearch.py"])


@nox.session(python="3.12")
def tests_dsl(session: nox.Session) -> None:
    """The Elasticsearch and OpenSearch sources; ELASTICSEARCH_URL / OPENSEARCH_URL add the runs on a real server."""
    run_source_tests(session, "dsl-tests", "django>=5.2,<5.3", ["tests/test_search_sources_dsl.py"])


@nox.session(python="3.13")
def tests_meilisearch(session: nox.Session) -> None:
    """The Meilisearch engine and source with the ``meilisearch`` extra, on the server at MEILI_URL / MEILI_API_KEY."""
    tests = ["tests/test_search_meilisearch.py", "tests/test_search_sources_meilisearch.py"]
    run_source_tests(session, "meilisearch-tests", "django>=6.1,<6.2", tests, package=".[meilisearch]")


@nox.session(python="3.12")
def lint(session: nox.Session) -> None:
    """ruff check, ruff format --check and zizmor (the workflows), with the versions of the lint group."""
    session.install(*nox.project.dependency_groups(PYPROJECT, "lint"))
    session.run("ruff", "check", ".")
    session.run("ruff", "format", "--check", "admin_api_mcp", "tests", "examples", "scripts", "noxfile.py")
    session.run("zizmor", "--offline", ".github/workflows")
